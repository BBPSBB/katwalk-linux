#pragma once

// Included inside hud. The OpenXR compositor projects these LOCAL-space surfaces
// for each eye. Only their poses and the floor's crop change while walking.
namespace practice {

constexpr float panelWidth = .92f, panelDistance = 1.33f;
constexpr int period = 192, pixelsPerMetre = 24;
constexpr int skyX = 772, skyWidth = 504, skyHeight = 315;
constexpr int postY = 640, postWidth = 48, postHeight = 156;
constexpr size_t maxLayers = 15;  // leave a layer for the control panel
static_assert(KATWALK_ROOM_W >= skyX + skyWidth && KATWALK_ROOM_H >= postY + postHeight);

struct Color {
    uint8_t r, g, b, a = 255;
};

Color blend(Color from, Color to, float t) {
    t = std::min(1.f, std::max(0.f, t));
    auto channel = [t](int a, int b) { return uint8_t(a + t * (b - a) + .5f); };
    return {channel(from.r, to.r), channel(from.g, to.g), channel(from.b, to.b)};
}

void paint(uint8_t *pixels, bool bgra) {
    std::memset(pixels, 0, roomSurface.bytes());
    auto put = [&](int x, int y, Color c) {
        auto *p = pixels + (y * KATWALK_ROOM_W + x) * 4;
        p[0] = bgra ? c.b : c.r;
        p[1] = c.g;
        p[2] = bgra ? c.r : c.b;
        p[3] = c.a;
    };
    constexpr Color lime{217, 248, 91}, amber{255, 190, 108};
    // Narrow illuminated running lanes. Each chevron is two metres apart.
    for (int v = 0; v < period; ++v) for (int u = 0; u < period; ++u) {
        int x = std::min(u, period-u);
        Color c = x < 42 ? Color{42, 57, 57} : Color{27, 40, 44};
        if (x % 24 == 0 || v % 24 == 0) c = blend(c, {100, 131, 135}, .38f);
        if (x == 36 || (x >= 37 && x < 42 && v % 24 < 2)) c = {138, 178, 157};
        if (x == 42) c = {85, 109, 110};
        if (x <= 8 && iabs(v % 48 - 19 - x / 2) <= 1) c = lime;
        if (x < 2 && v % 48 >= 29 && v % 48 < 37) c = {137, 163, 128};
        int ring = (x - 48)*(x - 48) + (v - 96)*(v - 96);
        if (ring < 110) c = ring > 80 ? lime : Color{18, 30, 34};
        for (int y = v; y < 4*period; y += period)
            for (int i = u; i < 4*period; i += period) put(i, y, c);
    }

    // Twilight mountain ridges on a four-sided horizon. A single sun marks
    // the initial forward direction. Repeat the ridge heights at the joins.
    constexpr Color zenith{14, 32, 53};
    for (int x = 0; x < skyWidth; ++x) {
        double t = 6.28318530718 * x / (skyWidth - 1);
        int peaks = int(211 + 14*std::sin(3*t) + 10*std::sin(7*t) +
                        4*std::sin(17*t) + 2*std::sin(47*t) + std::sin(109*t));
        int ridge = int(226 + 10*std::sin(4*t) + 4*std::sin(11*t) + 2*std::sin(31*t));
        int hill = int(242 + 6*std::sin(3*t) + 2*std::sin(16*t));
        for (int y = 0; y < skyHeight; ++y) {
            Color c = blend(zenith, {97, 157, 167}, (y - 30) / 170.f);
            if (y > 185) c = blend(c, {253, 199, 144}, (y - 185) / 60.f);
            if (y > peaks) c = {78, 117, 128};
            if (y > ridge) c = {49, 80, 92};
            if (y > hill) c = blend({26, 53, 63}, {30, 43, 46}, (y - 245) / 33.f);
            put(skyX + x, y, c);
            if (y <= peaks) {
                int d2 = (x - 305)*(x - 305) + (y - 177)*(y - 177);
                c = blend(c, {255, 210, 149}, 1800.f / (d2 + 1800.f));
                if (d2 < 16*16) c = {255, 243, 206};
            }
            put(skyX + x, y + skyHeight + 4, c);
        }
    }

    // Rounded light posts stand on the lane markings. Alternate illuminated
    // bands make consecutive pairs distinguishable when passing them.
    for (int variant = 0; variant < 2; ++variant) {
        Color light = variant ? amber : lime;
        for (int y = 0; y < postHeight; ++y) for (int x = 0; x < postWidth; ++x) {
            int d = iabs(x - postWidth/2);
            Color c{0, 0, 0, 0};
            if (y > 144 && d < 21) c = {17, 26, 31};
            if (d < 12 && (y > 14 || (y-14)*(y-14) + d*d < 12*12)) {
                c = blend({79, 104, 110}, {18, 35, 44}, (x - 13)/20.f);
                if (y < 25 || (y >= 30 && y < 34) ||
                    (variant && y >= 38 && y < 42) || (d <= 1 && y > 55 && y < 129))
                    c = blend(light, {255, 255, 230}, .4f - d/20.f);
            }
            put(skyX + variant*postWidth + x, postY + y, c);
        }
    }
}

struct Scene {
    XrSwapchain atlas = XR_NULL_HANDLE;
    uint32_t limit = 0;
    float revision = 0;
    XrVector3f displacement{};
    bool active = false;
    bool anchored = false;
    XrPosef origin{};
    std::array<XrCompositionLayerQuad, maxLayers> layers{};
    size_t count = 0;

    // Anchor once per trial. Never feed head bob, pitch or yaw changes back
    // into the world. The runtime already handles them for both eyes.
    void place(XrSpace space, XrQuaternionf yaw, XrVector3f head) {
        count = 0;
        if (!active || !atlas) {
            anchored = false;
            return;
        }
        if (!anchored) {
            origin = {yaw, head};
            anchored = true;
        }
        const auto offset = qrot(qconj(origin.orientation), displacement);
        auto add = [&](XrRect2Di rect, float w, float h, XrVector3f pos, XrQuaternionf orientation) {
            if (count + 1 >= limit || count >= layers.size()) return;
            auto &layer = layers[count++];
            layer = {XR_TYPE_COMPOSITION_LAYER_QUAD};
            layer.layerFlags = XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT;
            layer.space = space;
            layer.eyeVisibility = XR_EYE_VISIBILITY_BOTH;
            layer.subImage = {atlas, rect, 0};
            layer.pose = offsetPose(origin, {orientation, pos});
            layer.size = {w, h};
        };
        // Distant skyline has negligible translational parallax and is
        // independent of the wrapping running lanes.
        if (limit >= 8) {
            for (int i = 0; i < 4; ++i) {
                auto side = qeulerXYZ(0, i*90.f, 0);
                int y = i == 0 ? skyHeight + 4 : 0;
                add({{skyX, y}, {skyWidth, skyHeight}}, 160.1f, 100.1f,
                    qrot(side, {0, 30, -80}), side);
            }
            add({{skyX + 8, 4}, {8, 8}}, 161, 161, {0, 80, 0}, qeulerXYZ(90, 0, 0));
        }

        // Slide a 24 m crop over a 32 m repeating texture. Apply the
        // sub-texel remainder to the quad pose so slow steps stay smooth.
        constexpr float floorY = -1.6f;
        auto phase = [](float metres) {
            return (metres - 8.f * std::floor(metres/8.f - .5f) - 4.f) * pixelsPerMetre;
        };
        float u = phase(offset.x), v = phase(offset.z);
        add({{int(u), int(v)}, {3*period, 3*period}}, 24, 24,
            {(int(u)-u)/pixelsPerMetre, floorY, (int(v)-v)/pixelsPerMetre},
            qeulerXYZ(-90, 0, 0));

        // Draw the nearest posts last. The repeating grid is fixed relative
        // to the floor, including when moving backwards across the origin.
        struct Post { float x, z, distance; int variant; };
        std::array<Post, 18> posts{};
        int n = 0;
        int ix = int(std::round(offset.x / 8)), iz = int(std::floor(offset.z / 8));
        for (int i = ix-1; i <= ix+1; ++i) for (int j = iz-1; j <= iz+1; ++j) {
            for (float side : {-2.f, 2.f}) {
                float x = 8*i + side - offset.x, z = 8*j + 4 - offset.z;
                float d = std::sqrt(x*x + z*z);
                if (d < .5f || d >= 10.f) continue;
                Post p{x, z, d, j & 1};
                int k = n++;
                while (k && posts[k-1].distance > d) {
                    posts[k] = posts[k-1];
                    --k;
                }
                posts[k] = p;
            }
        }
        n = std::min(n, int(std::min<size_t>(limit, maxLayers+1) - count) - 1);
        while (n > 0) {
            auto p = posts[--n];
            float scale = std::min({1.f, 10.f-p.distance, (p.distance-.5f)*2});
            float half = poseAtan2(-p.x, -p.z)*.5f;
            add({{skyX + p.variant*postWidth, postY}, {postWidth, postHeight}},
                .56f*scale, 1.82f*scale, {p.x, floorY + .91f*scale, p.z},
                {0, std::sin(half), 0, std::cos(half)});
        }
    }
};

} // namespace practice
