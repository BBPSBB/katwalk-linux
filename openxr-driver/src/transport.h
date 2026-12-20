#pragma once

#include "katwalk_shm.h"

#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <string>

#include <fcntl.h>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace transport {

constexpr const char *sharedDir = "/tmp/katwalk";

inline std::array<std::string, 3> paths() {
    const char *xdg = std::getenv("XDG_RUNTIME_DIR");
    std::string runtime = "/run/user/" + std::to_string(getuid()) + "/katwalk";
    std::string configured = xdg && *xdg == '/' ? std::string(xdg) + "/katwalk" : "";
    if (configured == runtime || configured == sharedDir) configured.clear();
    return {configured, runtime, sharedDir};
}

// Anchor file access to the verified directory. Never truncate before inspecting
// the opened descriptor. An existing mapping can still be in use by another process.
inline int openFile(const std::string &dir, const char *name, int flags, size_t size = 0) {
    if (dir.empty()) return -1;
    if (flags & O_CREAT) ::mkdir(dir.c_str(), 0700);
    int parent = ::open(dir.c_str(), O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC | O_RDONLY);
    if (parent < 0) return -1;
    struct stat folder{}, outer{};
    bool privateRoot = fstatat(parent, "..", &outer, 0) == 0 &&
                       outer.st_uid == getuid() && !(outer.st_mode & 0077);
    if (fstat(parent, &folder) || folder.st_uid != getuid() ||
        (!privateRoot && (folder.st_mode & 0022))) {
        ::close(parent);
        return -1;
    }

    flags |= O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC;
    int fd = openat(parent, name, flags & ~O_CREAT);
    bool created = false;
    if (fd < 0 && errno == ENOENT && (flags & O_CREAT)) {
        fd = openat(parent, name, flags | O_EXCL, 0600);
        created = fd >= 0;
    }
    ::close(parent);
    if (fd < 0) return -1;
    struct stat file{};
    bool privateDir = privateRoot || !(folder.st_mode & 0077);
    if (fstat(fd, &file) || file.st_uid != getuid() || !S_ISREG(file.st_mode) ||
        file.st_nlink != 1 || (!privateDir && (file.st_mode & 0022))) {
        ::close(fd);
        return -1;
    }
    if (size && file.st_size != static_cast<off_t>(size)) {
        if (!created || ftruncate(fd, size)) {
            ::close(fd);
            return -1;
        }
    }
    return fd;
}

template<typename T>
T *mapOutput(const char *name, int *lockFd = nullptr, const std::string &dir = sharedDir) {
    int fd = openFile(dir, name, O_CREAT | O_RDWR, sizeof(T));
    if (fd < 0) return nullptr;
    if (lockFd && flock(fd, LOCK_EX | LOCK_NB)) {
        ::close(fd);
        return nullptr;
    }
    void *m = mmap(nullptr, sizeof(T), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (!lockFd || m == MAP_FAILED) ::close(fd);
    else *lockFd = fd;
    return m == MAP_FAILED ? nullptr : static_cast<T *>(m);
}

using Clock = std::chrono::steady_clock;
// Twelve missed reports at the observed 48 Hz, matching the receiver's freshness window.
constexpr auto freshness = std::chrono::milliseconds(250);

struct Input {
    int fd = -1;
    KatInput latest{};
    bool observed = false;
    Clock::time_point changed{};

    void reset() {
        if (fd >= 0) ::close(fd);
        fd = -1;
        observed = false;
        changed = {};
    }

    void refresh(const std::string &dir) {
        int next = openFile(dir, "input", O_RDONLY, sizeof(KatInput));
        struct stat oldFile{}, newFile{};
        if (fd >= 0 && next >= 0 && !fstat(fd, &oldFile) && !fstat(next, &newFile) &&
            oldFile.st_dev == newFile.st_dev && oldFile.st_ino == newFile.st_ino) {
            ::close(next);
            return;
        }
        reset();
        fd = next;
    }

    bool sample(KatInput &value, Clock::time_point now) {
        if (fd < 0) return false;
        // A short read fails closed even when a file shrinks after it was opened.
        KatInput sample{};
        if (pread(fd, &sample, sizeof(sample), 0) != sizeof(sample)) {
            reset();
            return false;
        }
        if (!observed || latest.seq != sample.seq) {
            if (observed) changed = now;
            latest = sample;
            observed = true;
        }
        value = latest;
        return changed != Clock::time_point{} && now - changed < freshness;
    }
};

struct Stick {
    std::array<Input, 3> sources{};
    Clock::time_point nextProbe{}, lastPoll{};

    void reset() {
        for (auto &src : sources) src.reset();
        nextProbe = lastPoll = {};
    }

    bool read(float &x, float &y, Clock::time_point now, const std::array<std::string, 3> &dirs,
              uint32_t *buttons = nullptr) {
        if (buttons) *buttons = 0;
        if (now - lastPoll >= freshness) reset();
        lastPoll = now;
        if (now >= nextProbe) {
            for (size_t i = 0; i < sources.size(); ++i) sources[i].refresh(dirs[i]);
            nextProbe = now + freshness;
        }
        // Observe the mirrors even when the first is healthy. An old sequence
        // difference on a dormant fallback must not revive stale movement.
        KatInput selected{};
        bool live = false;
        for (auto &src : sources) {
            KatInput value{};
            if (src.sample(value, now) && !live) {
                selected = value;
                live = true;
            }
        }
        if (!live || !std::isfinite(selected.x) || !std::isfinite(selected.y)) return false;
        x = std::fmax(-1.f, std::fmin(1.f, selected.x));
        y = std::fmax(-1.f, std::fmin(1.f, selected.y));
        constexpr float deadzone = 0.05f;
        if (x*x + y*y < deadzone*deadzone) return false;
        if (buttons) *buttons = selected.buttons;
        return true;
    }
};

} // namespace transport
