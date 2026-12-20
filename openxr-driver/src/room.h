#pragma once

// Included after the layer so the standalone client can verify that the loader
// actually routed a frame through this copy of the HUD.
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

#ifndef XR_USE_GRAPHICS_API_VULKAN
#define XR_USE_GRAPHICS_API_VULKAN
#endif
#include <vulkan/vulkan.h>
#include <openxr.h>
#include <openxr_platform.h>

namespace {
namespace room {

constexpr char name[] = "KAT Walk Calibration";

struct Failure {
    const char *message;
    int code = 0;
};

void check(XrResult result, const char *operation) {
    if (XR_FAILED(result) || result == XR_SESSION_LOSS_PENDING)
        throw Failure{operation, result};
}

template<typename T>
T symbol(void *library, const char *entry) {
    auto fn = reinterpret_cast<T>(dlsym(library, entry));
    if (!fn) throw Failure{entry};
    return fn;
}

struct Client {
    void *loader = nullptr, *vulkan = nullptr;
    PFN_xrGetInstanceProcAddr getProc = nullptr;
    PFN_xrDestroyInstance destroyInstance = nullptr;
    PFN_xrDestroySession destroySession = nullptr;
    PFN_xrDestroyActionSet destroySet = nullptr;
    PFN_vkDestroyInstance destroyVkInstance = nullptr;
    PFN_vkDestroyDevice destroyDevice = nullptr;
    XrInstance instance = XR_NULL_HANDLE;
    XrSystemId system = XR_NULL_SYSTEM_ID;
    XrSession session = XR_NULL_HANDLE;
    XrActionSet actions = XR_NULL_HANDLE;
    XrGraphicsBindingVulkan2KHR binding{XR_TYPE_GRAPHICS_BINDING_VULKAN2_KHR};

    ~Client() {
        // The HUD releases its swapchain and staging resources in xrDestroySession.
        if (session) destroySession(session);
        if (actions) destroySet(actions);
        if (binding.device) destroyDevice(binding.device, nullptr);
        if (binding.instance) destroyVkInstance(binding.instance, nullptr);
        if (instance) destroyInstance(instance);
        if (vulkan) dlclose(vulkan);
        if (loader) dlclose(loader);
    }

    template<typename T>
    T proc(const char *entry) {
        PFN_xrVoidFunction fn = nullptr;
        check(getProc(instance, entry, &fn), entry);
        if (!fn) throw Failure{entry};
        return reinterpret_cast<T>(fn);
    }

#define ROOM_XR(entry) proc<PFN_##entry>(#entry)

    void open() {
        loader = dlopen("libopenxr_loader.so.1", RTLD_NOW | RTLD_LOCAL);
        if (!loader) throw Failure{"Cannot load the OpenXR loader (libopenxr_loader.so.1)."};
        getProc = symbol<PFN_xrGetInstanceProcAddr>(loader, "xrGetInstanceProcAddr");
        destroyInstance = symbol<PFN_xrDestroyInstance>(loader, "xrDestroyInstance");
        const char *extension = XR_KHR_VULKAN_ENABLE2_EXTENSION_NAME;
        XrInstanceCreateInfo info{XR_TYPE_INSTANCE_CREATE_INFO};
        std::strcpy(info.applicationInfo.applicationName, name);
        info.applicationInfo.apiVersion = XR_API_VERSION_1_0;
        info.enabledExtensionCount = 1;
        info.enabledExtensionNames = &extension;
        XrInstance created = XR_NULL_HANDLE;
        check(ROOM_XR(xrCreateInstance)(&info, &created),
              "Cannot start OpenXR. Check the active runtime and XR_KHR_vulkan_enable2 support.");
        instance = created;
        XrSystemGetInfo hmd{XR_TYPE_SYSTEM_GET_INFO};
        hmd.formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY;
        check(ROOM_XR(xrGetSystem)(instance, &hmd, &system), "Connect the headset to the OpenXR runtime.");
        graphics();
        destroySession = ROOM_XR(xrDestroySession);
        XrSessionCreateInfo sessionInfo{XR_TYPE_SESSION_CREATE_INFO};
        sessionInfo.next = &binding;
        sessionInfo.systemId = system;
        XrSession createdSession = XR_NULL_HANDLE;
        check(ROOM_XR(xrCreateSession)(instance, &sessionInfo, &createdSession), "xrCreateSession");
        session = createdSession;
        controllers();
    }

    void graphics() {
        vulkan = dlopen("libvulkan.so.1", RTLD_NOW | RTLD_LOCAL);
        if (!vulkan) throw Failure{"Cannot load Vulkan (libvulkan.so.1)."};
        auto vkProc = symbol<PFN_vkGetInstanceProcAddr>(vulkan, "vkGetInstanceProcAddr");
        destroyVkInstance = symbol<PFN_vkDestroyInstance>(vulkan, "vkDestroyInstance");
        destroyDevice = symbol<PFN_vkDestroyDevice>(vulkan, "vkDestroyDevice");
        auto queues = symbol<PFN_vkGetPhysicalDeviceQueueFamilyProperties>(
            vulkan, "vkGetPhysicalDeviceQueueFamilyProperties");

        XrGraphicsRequirementsVulkan2KHR requirements{XR_TYPE_GRAPHICS_REQUIREMENTS_VULKAN2_KHR};
        check(ROOM_XR(xrGetVulkanGraphicsRequirements2KHR)(instance, system, &requirements),
              "xrGetVulkanGraphicsRequirements2KHR");
        const auto min = requirements.minApiVersionSupported;
        VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
        app.pApplicationName = name;
        app.apiVersion = VK_MAKE_API_VERSION(0, XR_VERSION_MAJOR(min), XR_VERSION_MINOR(min), 0);
        VkInstanceCreateInfo vi{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
        vi.pApplicationInfo = &app;
        XrVulkanInstanceCreateInfoKHR ci{XR_TYPE_VULKAN_INSTANCE_CREATE_INFO_KHR};
        ci.systemId = system;
        ci.pfnGetInstanceProcAddr = vkProc;
        ci.vulkanCreateInfo = &vi;
        VkResult result = VK_SUCCESS;
        VkInstance vkInstance = VK_NULL_HANDLE;
        check(ROOM_XR(xrCreateVulkanInstanceKHR)(instance, &ci, &vkInstance, &result),
              "xrCreateVulkanInstanceKHR");
        if (result != VK_SUCCESS) throw Failure{"vkCreateInstance", result};
        binding.instance = vkInstance;

        XrVulkanGraphicsDeviceGetInfoKHR gpu{XR_TYPE_VULKAN_GRAPHICS_DEVICE_GET_INFO_KHR};
        gpu.systemId = system;
        gpu.vulkanInstance = binding.instance;
        check(ROOM_XR(xrGetVulkanGraphicsDevice2KHR)(instance, &gpu, &binding.physicalDevice),
              "xrGetVulkanGraphicsDevice2KHR");
        uint32_t count = 0;
        queues(binding.physicalDevice, &count, nullptr);
        std::vector<VkQueueFamilyProperties> families(count);
        queues(binding.physicalDevice, &count, families.data());
        uint32_t family = 0;
        while (family < count && !(families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT)) ++family;
        if (family == count) throw Failure{"No Vulkan graphics queue for the headset."};
        binding.queueFamilyIndex = family;
        float priority = 1.0f;
        VkDeviceQueueCreateInfo queue{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
        queue.queueFamilyIndex = family;
        queue.queueCount = 1;
        queue.pQueuePriorities = &priority;
        VkDeviceCreateInfo device{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
        device.queueCreateInfoCount = 1;
        device.pQueueCreateInfos = &queue;
        XrVulkanDeviceCreateInfoKHR di{XR_TYPE_VULKAN_DEVICE_CREATE_INFO_KHR};
        di.systemId = system;
        di.pfnGetInstanceProcAddr = vkProc;
        di.vulkanPhysicalDevice = binding.physicalDevice;
        di.vulkanCreateInfo = &device;
        VkDevice vkDevice = VK_NULL_HANDLE;
        check(ROOM_XR(xrCreateVulkanDeviceKHR)(instance, &di, &vkDevice, &result),
              "xrCreateVulkanDeviceKHR");
        if (result != VK_SUCCESS) throw Failure{"vkCreateDevice", result};
        binding.device = vkDevice;
    }

    void controllers() {
        // The implicit layer adds its own two-handed aim, grip and button bindings
        // to each suggestion and its own action set to attach and sync.
        destroySet = ROOM_XR(xrDestroyActionSet);
        XrActionSetCreateInfo set{XR_TYPE_ACTION_SET_CREATE_INFO};
        std::strcpy(set.actionSetName, "calibration");
        std::strcpy(set.localizedActionSetName, name);
        XrActionSet created = XR_NULL_HANDLE;
        check(ROOM_XR(xrCreateActionSet)(instance, &set, &created), "xrCreateActionSet");
        actions = created;
        XrActionCreateInfo action{XR_TYPE_ACTION_CREATE_INFO};
        action.actionType = XR_ACTION_TYPE_POSE_INPUT;
        std::strcpy(action.actionName, "pointer");
        std::strcpy(action.localizedActionName, "Calibration pointer");
        XrActionSuggestedBinding pointer{};
        check(ROOM_XR(xrCreateAction)(actions, &action, &pointer.action), "xrCreateAction");
        auto path = ROOM_XR(xrStringToPath);
        check(path(instance, "/user/hand/right/input/aim/pose", &pointer.binding), "xrStringToPath");
        auto suggest = ROOM_XR(xrSuggestInteractionProfileBindings);
        XrInteractionProfileSuggestedBinding profile{XR_TYPE_INTERACTION_PROFILE_SUGGESTED_BINDING};
        profile.countSuggestedBindings = 1;
        profile.suggestedBindings = &pointer;
        bool accepted = false;
        for (auto *id : {"/interaction_profiles/oculus/touch_controller",
                         "/interaction_profiles/valve/index_controller",
                         "/interaction_profiles/htc/vive_controller",
                         "/interaction_profiles/microsoft/motion_controller",
                         "/interaction_profiles/khr/simple_controller"}) {
            check(path(instance, id, &profile.interactionProfile), "xrStringToPath");
            XrResult result = suggest(instance, &profile);
            if (result == XR_ERROR_PATH_UNSUPPORTED) continue;
            check(result, "xrSuggestInteractionProfileBindings");
            accepted = true;
        }
        if (!accepted) throw Failure{"OpenXR rejected all calibration controller profiles."};
        XrSessionActionSetsAttachInfo attach{XR_TYPE_SESSION_ACTION_SETS_ATTACH_INFO};
        attach.countActionSets = 1;
        attach.actionSets = &actions;
        check(ROOM_XR(xrAttachSessionActionSets)(session, &attach), "xrAttachSessionActionSets");
    }

    void run(int (*tick)(), std::chrono::seconds startupTimeout) {
        auto poll = ROOM_XR(xrPollEvent);
        auto begin = ROOM_XR(xrBeginSession);
        auto stop = ROOM_XR(xrRequestExitSession);
        auto end = ROOM_XR(xrEndSession);
        auto sync = ROOM_XR(xrSyncActions);
        auto waitFrame = ROOM_XR(xrWaitFrame);
        auto beginFrame = ROOM_XR(xrBeginFrame);
        auto endFrame = ROOM_XR(xrEndFrame);
        XrSessionBeginInfo start{XR_TYPE_SESSION_BEGIN_INFO};
        start.primaryViewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO;
        XrActiveActionSet active{actions, XR_NULL_PATH};
        XrActionsSyncInfo input{XR_TYPE_ACTIONS_SYNC_INFO};
        input.countActiveActionSets = 1;
        input.activeActionSets = &active;
        XrFrameWaitInfo wait{XR_TYPE_FRAME_WAIT_INFO};
        XrFrameBeginInfo frame{XR_TYPE_FRAME_BEGIN_INFO};
        XrFrameEndInfo submit{XR_TYPE_FRAME_END_INFO};
        submit.environmentBlendMode = XR_ENVIRONMENT_BLEND_MODE_OPAQUE;
        using Clock = std::chrono::steady_clock;
        auto deadline = Clock::now() + startupTimeout;
        bool running = false, exiting = false, submitted = false;
        for (;;) {
            for (;;) {
                XrEventDataBuffer event{XR_TYPE_EVENT_DATA_BUFFER};
                XrResult result = poll(instance, &event);
                if (result == XR_EVENT_UNAVAILABLE) break;
                check(result, "xrPollEvent");
                if (event.type == XR_TYPE_EVENT_DATA_INSTANCE_LOSS_PENDING)
                    throw Failure{"OpenXR runtime disconnected."};
                if (event.type != XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) continue;
                auto &change = reinterpret_cast<const XrEventDataSessionStateChanged &>(event);
                if (change.session != session) continue;
                switch (change.state) {
                case XR_SESSION_STATE_READY:
                    check(begin(session, &start), "xrBeginSession");
                    running = true;
                    break;
                case XR_SESSION_STATE_STOPPING:
                    check(end(session), "xrEndSession");
                    return;
                case XR_SESSION_STATE_EXITING:
                    return;
                case XR_SESSION_STATE_LOSS_PENDING:
                    throw Failure{"OpenXR headset session lost."};
                default: break;
                }
            }
            if (!exiting && tick()) {
                if (!running) return;
                check(stop(session), "xrRequestExitSession");
                exiting = true;
                deadline = Clock::now() + std::chrono::seconds(2);
                continue; // Drain a queued STOPPING before blocking on another frame.
            }
            // Keep pumping frames until STOPPING, but never strand the child if
            // the runtime ignores exit or the implicit layer was never loaded.
            if ((exiting || !submitted) && Clock::now() >= deadline) {
                if (exiting) return;
                if (!running) throw Failure{"OpenXR session did not start. Check the headset connection."};
                throw Failure{"No calibration panel submitted. Check headset tracking and the KAT Walk OpenXR layer in Setup."};
            }
            if (!running) {
                usleep(10000);
                continue;
            }
            XrFrameState state{XR_TYPE_FRAME_STATE};
            check(waitFrame(session, &wait, &state), "xrWaitFrame");
            check(beginFrame(session, &frame), "xrBeginFrame");
            check(sync(session, &input), "xrSyncActions");
            submit.displayTime = state.predictedDisplayTime;
            // Only the layer contributes a quad. The host owns no swapchain.
            check(endFrame(session, &submit), "xrEndFrame");
            submitted = submitted || hud::roomSubmitted();
        }
    }
#undef ROOM_XR
};

} // namespace room
} // namespace

extern "C" __attribute__((visibility("default")))
int katwalkRunCalibration(int (*tick)(), char *error, uint32_t capacity) {
    if (error && capacity) error[0] = '\0';
    try {
        const char *dir = std::getenv("KATWALK_CALIBRATION_DIR");
        struct stat st{};
        if (!dir || *dir != '/' || lstat(dir, &st) || !S_ISDIR(st.st_mode) ||
            st.st_uid != getuid() || (st.st_mode & 0077))
            throw room::Failure{"Calibration requires a private KATWALK_CALIBRATION_DIR."};
        if (!tick) throw room::Failure{"Missing calibration callback."};
        if (tick()) return 0;
        room::Client client;
        client.open();
        client.run(tick, std::chrono::seconds(15));
        return 0;
    } catch (const room::Failure &failure) {
        if (error && capacity) {
            if (failure.code)
                std::snprintf(error, capacity, "%s (%d)", failure.message, failure.code);
            else
                std::snprintf(error, capacity, "%s", failure.message);
        }
    } catch (...) {
        if (error && capacity) std::snprintf(error, capacity, "OpenXR calibration failed.");
    }
    return 1;
}
