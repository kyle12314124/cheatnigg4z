#pragma once
#include "game.hpp"
#include <imgui.h>
#include <algorithm>
#include <cmath>
#include <cstdio>

struct EspCfg {
    bool box = true;
    bool box_corner = false;      // corner brackets instead of a full frame
    bool box_fill = false;        // faint wash inside the box
    bool outline = true;          // 1 px dark rim so the box reads on any map
    bool skeleton = true;
    bool skel_joints = true;      // joint dots, so a thin far skeleton still reads
    bool skel_thick = true;       // stroke width follows the body's screen size
    bool health = true;
    bool hp_ramp = true;          // green -> yellow -> red instead of one flat colour
    bool hp_text = true;
    bool distance = true;
    bool head_dot = true;
    bool snapline = false;
    bool offscreen = false;       // edge arrows for targets outside the view
    // Who gets a box at all.
    //
    //   0 = every pawn the entity list offers, full alpha, no visibility test -
    //       nothing about the draw depends on our eyes, our observer bit or the
    //       spotted mask. This is the default: the ESP shows the world, not the
    //       slice of it we happen to be looking at.
    //   1 = every pawn, but the ones we cannot see are faded
    //   2 = only pawns we can see (the old wall check)
    //
    // Mode 0 also skips the mask read per pawn, so it is the cheapest of the three.
    int vis_mode = 0;
    bool teammates = true;   // draw our own side too - the ESP shows the server, not a team

    float max_dist_m = 0.f;       // 0 = unlimited: distance is not a visibility question
    float recoil_cam = 2.f;       // punch * weapon_recoil_scale; 0 disables
    float fov_circle = 0.f;       // aim fov drawn on screen; 0 hides it
    float hidden_alpha = 0.35f;   // what an unseen target fades to
    float skel_width = 1.f;       // multiplier on the skeleton stroke
    float smooth_ms = 45.f;       // max temporal EMA at rest; drops as the body moves

    // How long a body keeps a faint box after the server stops sending it.
    //
    // A player outside your PVS is not in the entity list at all - not dormant,
    // absent - so there is no position to read and no box to draw. What we *can*
    // do is remember where they were and keep a thin ghost there for a few
    // seconds, which is the difference between "the ESP lost them" and "they
    // walked out of the networked set". 0 disables it.
    float ghost_ms = 3000.f;

    float box_color[4]    = { 0.16f, 0.95f, 0.45f, 1.f };
    float skel_color[4]   = { 0.92f, 0.92f, 0.98f, 1.f };
    float health_color[4] = { 0.20f, 0.90f, 0.30f, 1.f };
    float target_color[4] = { 1.00f, 0.28f, 0.35f, 1.f };   // aim target
    float team_color[4]   = { 0.45f, 0.72f, 1.00f, 1.f };   // your own side
};

namespace espx {

// A chain is drawn as one polyline instead of N separate segments. That matters
// for more than vertex count: separate segments leave a visible notch at every
// joint, and a knee that does not meet its thigh is what makes a skeleton read
// as "lines near a person" rather than as a body.
struct Chain {
    int idx[6];
    int n;
    float weight;   // relative stroke width: the spine is the thickest line
};

inline constexpr Chain kChains[] = {
    { { kPelvis, kSpine1, kSpine2, kSpine3, kNeck, kHead }, 6, 1.10f },
    { { kSpine3, kLShldr, kLElbow, kLHand }, 4, 0.90f },
    { { kSpine3, kRShldr, kRElbow, kRHand }, 4, 0.90f },
    { { kPelvis, kLHip,  kLKnee,  kLFoot  }, 4, 1.00f },
    { { kPelvis, kRHip,  kRKnee,  kRFoot  }, 4, 1.00f },
};
inline constexpr int kChainCount = static_cast<int>(sizeof kChains / sizeof kChains[0]);

inline ImU32 col(const float c[4], float alpha = 1.f) {
    return ImGui::ColorConvertFloat4ToU32(ImVec4(c[0], c[1], c[2], c[3] * alpha));
}

// A dark rim under every line keeps the overlay legible against bright walls
// without thickening the coloured stroke.
inline constexpr ImU32 kRim = IM_COL32(0, 0, 0, 150);

// One stroke width for the whole body, from how many pixels tall it is. A fixed
// 1.4 px line is a hair at 5 m and a bright blob at 60 m; this tracks the body
// so distance stops changing what the skeleton looks like.
inline float stroke_for(float body_px, float mult) {
    const float t = body_px * 0.010f;
    return std::clamp(t, 0.85f, 2.30f) * (mult > 0.f ? mult : 1.f);
}

// 0 hp red, 50 yellow, 100 mint: the bar reads before the number does.
inline ImU32 hp_ramp_color(int hp, float alpha) {
    const float f = std::clamp(static_cast<float>(hp) / 100.f, 0.f, 1.f);
    const float r = (f < 0.5f) ? 0.95f : 0.95f - (f - 0.5f) * 1.58f;
    const float g = (f < 0.5f) ? 0.20f + f * 1.30f : 0.85f + (f - 0.5f) * 0.20f;
    return ImGui::ColorConvertFloat4ToU32(ImVec4(r, g, 0.25f, std::clamp(alpha, 0.f, 1.f)));
}

inline void corner_box(ImDrawList* dl, ImVec2 a, ImVec2 b, ImU32 c, ImU32 rim, float thick) {
    const float w = b.x - a.x;
    const float h = b.y - a.y;
    const float dx = std::min(w * 0.28f, h * 0.30f);
    const float dy = std::min(h * 0.22f, w * 0.45f);
    if (dx < 1.5f || dy < 1.5f) return;

    const ImVec2 seg[8][2] = {
        { ImVec2(a.x, a.y), ImVec2(a.x + dx, a.y) },
        { ImVec2(a.x, a.y), ImVec2(a.x, a.y + dy) },
        { ImVec2(b.x - dx, a.y), ImVec2(b.x, a.y) },
        { ImVec2(b.x, a.y), ImVec2(b.x, a.y + dy) },
        { ImVec2(a.x, b.y - dy), ImVec2(a.x, b.y) },
        { ImVec2(a.x, b.y), ImVec2(a.x + dx, b.y) },
        { ImVec2(b.x, b.y - dy), ImVec2(b.x, b.y) },
        { ImVec2(b.x - dx, b.y), ImVec2(b.x, b.y) },
    };
    for (const auto& s : seg) dl->AddLine(s[0], s[1], rim, thick + 1.6f);
    for (const auto& s : seg) dl->AddLine(s[0], s[1], c, thick);
}

inline void fov_circle(ImDrawList* dl, float w, float h, float radius, ImU32 c) {
    if (radius < 2.f) return;
    const ImVec2 mid(w * 0.5f, h * 0.5f);
    dl->AddCircle(mid, radius, kRim, 64, 2.4f);
    dl->AddCircle(mid, radius, c, 64, 1.2f);
}

// A bone projected to a wild coordinate is not "off screen", it is a projection
// failure: a joint behind the near plane flips and lands somewhere absurd, and
// one such point turns a skeleton into a line across the whole monitor. Anything
// this far outside the viewport is dropped.
inline bool sane_point(const Vec2& p, float w, float h) {
    const float mx = w * 0.4f;
    const float my = h * 0.6f;
    return p.x > -mx && p.x < w + mx && p.y > -my && p.y < h + my;
}

// Draw one chain as contiguous runs, so a chain with a bad joint splits instead
// of bridging the gap with a wrong line.
inline void chain_runs(ImDrawList* dl, const ImVec2* pts, const bool* ok, int n, ImU32 c, float thick) {
    int start = -1;
    for (int i = 0; i <= n; ++i) {
        const bool good = (i < n) && ok[i];
        if (good) {
            if (start < 0) start = i;
            continue;
        }
        if (start >= 0 && i - start >= 2)
            dl->AddPolyline(&pts[start], i - start, c, ImDrawFlags_None, thick);
        start = -1;
    }
}

// Pixels-per-unit the body is giving us, times its world-space shoulder span.
// Kept as a function so the clamp rules can be tested: a rotation-invariant
// width is the whole point, and a screen-space span is not one.
inline float box_width(float span_world, float px_per_unit, float height) {
    if (!(span_world > 4.f && span_world < 60.f) || !(px_per_unit > 0.f)) return height * 0.46f;
    const float span = span_world * 1.95f * px_per_unit;
    if (!(span > height * 0.12f)) return height * 0.46f;
    return std::clamp(span, height * 0.26f, height * 0.78f);
}

// Direction to a point in screen space, valid even when the point is behind the
// camera - which is exactly the case an off-screen indicator exists for.
inline bool screen_dir(const Cam& cam, const Vec3& p, float& sx, float& sy) {
    const float pr = cam.angles.x * kDeg2Rad;
    const float yr = cam.angles.y * kDeg2Rad;
    const float cp = std::cos(pr), sp = std::sin(pr);
    const float cy = std::cos(yr), sn = std::sin(yr);

    const Vec3 fwd{ cp * cy, cp * sn, -sp };
    const Vec3 right{ sn, -cy, 0.f };
    const Vec3 up = cross(right, fwd);

    const Vec3 d = p - cam.eye;
    const float depth = d.dot(fwd);
    const float rx = d.dot(right);
    const float ry = d.dot(up);

    if (depth > 1.f) {
        sx = rx / depth;
        sy = -ry / depth;
        return true;
    }

    // Behind: the projection would mirror, so use the flat direction and let the
    // arrow point at the shortest way round instead of through the camera.
    const float l = std::sqrt(rx * rx + ry * ry);
    if (l < 1e-3f) { sx = 0.f; sy = 1.f; return true; }
    sx = rx / l;
    sy = -ry / l;
    return true;
}

// Triangle sitting on the screen border, pointing at the target.
inline void edge_arrow(ImDrawList* dl, float sx, float sy, float w, float h, ImU32 c, ImU32 rim) {
    const float len = std::sqrt(sx * sx + sy * sy);
    if (len < 1e-4f) return;
    const float ux = sx / len;
    const float uy = sy / len;

    const float hw = w * 0.5f;
    const float hh = h * 0.5f;
    const float margin = std::min(w, h) * 0.07f;

    // How far the ray may travel before it leaves the inset border.
    const float tx = (std::fabs(ux) > 1e-4f) ? (hw - margin) / std::fabs(ux) : 1e9f;
    const float ty = (std::fabs(uy) > 1e-4f) ? (hh - margin) / std::fabs(uy) : 1e9f;
    const float t = std::min(tx, ty);
    if (!(t > 0.f) || t > 1e6f) return;

    const ImVec2 tip(hw + ux * t, hh + uy * t);
    const float s = std::max(5.f, std::min(w, h) * 0.015f);
    const ImVec2 base(tip.x - ux * s * 1.7f, tip.y - uy * s * 1.7f);
    const ImVec2 a(base.x - uy * s, base.y + ux * s);
    const ImVec2 b(base.x + uy * s, base.y - ux * s);

    dl->AddTriangleFilled(tip, a, b, c);
    dl->AddTriangle(tip, a, b, rim, 1.3f);
}

// Per-body temporal state. Screen coordinates are computed from a camera read
// this millisecond and positions that the server last moved up to a tick ago, so
// a body that is walking gets projected a hair ahead of where it is drawn, and
// the animation on top of that (idle sway, weapon bob, arms) moves the box every
// frame. That is the "ESP shakes" complaint, and no amount of maths fixes it
// because nothing is wrong: the inputs are noisy by nature.
//
// One exponential average per body, in world space, with a hard snap for the
// cases that are supposed to move fast - respawn, teleport, a body that left the
// frame and came back.
struct BodySmooth {
    int index = -1;
    bool init = false;
    bool bone_init = false;
    Vec3 head{};
    Vec3 foot{};
    Vec3 bone[kBoneCount]{};
    float width = 0.f;              // box width in px, same treatment
    std::uint64_t at = 0;           // last time this entry was updated

    // Speed is what decides how hard the filter is allowed to pull. A body that
    // is vibrating in place has no speed; a body crossing a doorway does.
    Vec3 last_raw{};
    float speed = 0.f;              // units per second, smoothed
    bool speed_init = false;

    // Last drawn pixels, so the panel can show how much the box actually moved:
    // raw versus smoothed, in px per frame.
    Vec2 px_raw{};
    Vec2 px_smooth{};
    bool px_init = false;

    // Last box actually drawn, and on which call. A body that is missing from
    // the snapshot for a single frame - one failed scalar read, one failed bone
    // read, a slot that is mid-recycle - used to blink out completely for that
    // frame, which reads as flicker rather than as a dropout. Keeping the last
    // corners lets the draw bridge a short gap with a faded box instead.
    ImVec2 lo{};
    ImVec2 hi{};
    bool   have_box = false;
    std::uint64_t box_at = 0;
    std::uint64_t box_frame = 0;
    float  box_alpha = 1.f;
    float  box_col[4] = { 1.f, 1.f, 1.f, 1.f };
    std::uint64_t first_at = 0;      // first frame this body was drawn, for the fade in
};

struct EspSmooth {
    static constexpr int kSlots = 128;
    BodySmooth slot[kSlots];
    std::uint64_t frame = 0;

    // EMA of how far the *raw* body was from the smoothed one, in pixels: the
    // number that answers "is it still shaking" without a debugger. Read by the
    // panel, so a smoothing setting can be judged instead of guessed at.
    float jitter_raw_px = 0.f;
    float jitter_px = 0.f;

    // Eight probes from the index, then the oldest of those eight is evicted.
    // Bodies are drawn once per frame so index collisions are rare; the probe
    // plus eviction is what stops a collision from resetting a state entry
    // every single frame, which would silently disable smoothing for that body.
    BodySmooth& get(int index) {
        const unsigned start = static_cast<unsigned>(index) % kSlots;
        unsigned oldest = start;
        for (unsigned i = 0; i < 8; ++i) {
            BodySmooth& s = slot[(start + i) % kSlots];
            if (s.index == index) return s;
            if (s.index < 0) {
                s = BodySmooth{};
                s.index = index;
                return s;
            }
            if (s.at < slot[oldest].at) oldest = (start + i) % kSlots;
        }
        BodySmooth& s = slot[oldest];
        s = BodySmooth{};
        s.index = index;
        return s;
    }
};

// One instance per process. draw_esp only ever runs on the render thread, so no
// lock: the aim thread reads world data, never this.
inline EspSmooth& smooth_state() {
    static EspSmooth s;
    return s;
}

// Frame-rate independent EMA weight: dt / (tau + dt). A 60 ms tau behaves the
// same at 30 fps and at 240, which a fixed per-frame lerp does not.
inline float blend_alpha(std::uint64_t dt_ms, float tau_ms) {
    if (dt_ms == 0 || tau_ms <= 0.f) return 0.f;
    return static_cast<float>(dt_ms) / (tau_ms + static_cast<float>(dt_ms));
}

// Anything that moved further than this in one frame is not walking. 150 units
// is a little over two body heights, so a sprint, a jump and a fall all stay
// inside it while a respawn across the map does not.
inline constexpr float kSnapUnits = 150.f;

// A CS2 player tops out near 6 m/s (250 units/s) running forward, so 320 units
// per second is "clearly moving". Below that the filter is allowed to work.
inline constexpr float kSprintUnits = 320.f;

// How hard the filter may pull, given how fast the body is going.
//
// A fixed tau is a bad trade in both directions: 60 ms is calm on a standing
// target and a visible lag on a strafing one (60 ms x 6 m/s = 36 cm of error,
// which is most of a shoulder). So the tau collapses toward the floor as speed
// rises - standing still gets the full filter, a sprint gets ~12% of it, which
// is under one frame of lag and therefore invisible.
inline float tau_for(float speed_units, float tau_max) {
    if (tau_max <= 0.f) return 0.f;
    const float moving = std::clamp(speed_units / kSprintUnits, 0.f, 1.f);
    return std::max(4.f, tau_max * (1.f - 0.88f * moving));
}

// Where the last-known box for a body would sit *now*.
//
// Reprojected from the world point it was remembered at, every frame, through the
// current camera - not cached as pixels. A pixel cache stays pinned to the wall it
// was on once you turn, which draws a box on a place nobody is standing, and that
// is worse than drawing nothing: it says "player here" while your eyes say the
// opposite. Turning away hides the ghost, exactly like it hides the body.
struct GhostBox {
    ImVec2 lo{}, hi{};
    float alpha = 0.f;      // multiplier on the body's own alpha
    bool bridge = false;    // a one-frame hiccup, not an absence
};

inline bool ghost_box(const Cam& cam, const BodySmooth& s, float w, float h,
                      std::uint64_t cur_frame, std::uint64_t now_frame,
                      float ghost_ms, GhostBox& out) {
    if (!s.have_box) return false;
    if (s.box_frame >= cur_frame) return false;     // drawn this frame; not a ghost
    const std::uint64_t age = now_frame - s.box_at;
    const std::uint64_t ghost = static_cast<std::uint64_t>(ghost_ms > 0.f ? ghost_ms : 0.f);
    const bool bridge = age <= 160;
    if (!bridge && !(ghost > 160 && age <= ghost)) return false;

    Vec2 gp{}, gf{};
    if (!cam.project(s.head, gp, w, h) || !cam.project(s.foot, gf, w, h)) return false;
    if (!sane_point(gp, w, h) || !sane_point(gf, w, h)) return false;

    const float gh = std::fabs(gf.y - gp.y);
    if (gh < 2.f) return false;
    const float gw = std::clamp(gh * 0.46f, 3.f, w * 0.6f);
    const float cx = (gp.x + gf.x) * 0.5f;
    out.lo = ImVec2(cx - gw * 0.5f, std::min(gp.y, gf.y));
    out.hi = ImVec2(cx + gw * 0.5f, std::max(gp.y, gf.y));
    out.bridge = bridge;
    out.alpha = bridge ? 0.20f + 0.45f * (1.f - static_cast<float>(age) / 160.f)
                       : 0.22f * (1.f - static_cast<float>(age - 160) /
                                          static_cast<float>(ghost - 160));
    return true;
}

} // namespace espx

// Returns how many bodies it actually drew, so a silent zero is visible in the
// panel instead of mysterious. `aim_index` is the entity the aimbot is locked on
// and gets the highlight colour, which makes "is it tracking" readable at a glance.
inline int draw_esp(ImDrawList* dl, const std::vector<Entity>& ents, const Cam& cam,
                    const EspCfg& cfg, float w, float h, int aim_index = -1) {
    if (cfg.fov_circle > 0.f) {
        espx::fov_circle(dl, w, h, cfg.fov_circle,
                         espx::col(cfg.box_color, 0.30f));
    }

    // Far to near, so a body that is in front is never covered by a box belonging
    // to someone behind it. Ten bodies sort in a few hundred nanoseconds and the
    // overlap only shows up exactly when it matters - two enemies in a doorway.
    espx::EspSmooth& ss = espx::smooth_state();
    const std::uint64_t now_frame = GetTickCount64();
    ++ss.frame;

    std::vector<const Entity*> order;
    order.reserve(ents.size());
    for (const Entity& e : ents) order.push_back(&e);
    std::sort(order.begin(), order.end(), [&](const Entity* a, const Entity* b) {
        return dist_units(cam.eye, a->origin) > dist_units(cam.eye, b->origin);
    });

    int drawn = 0;
    for (const Entity* ep : order) {
        const Entity& e = *ep;
        if (cfg.vis_mode >= 2 && !e.visible) continue;

        const float metres = units_to_metres(dist_units(cam.eye, e.origin));
        if (cfg.max_dist_m > 0.f && metres > cfg.max_dist_m) continue;

        // Per-body state is needed before the colour, so a box that has just
        // appeared can fade in instead of popping. A body that pops into view at
        // full alpha reads as the cheat reacting; 90 ms of ramp reads as the body
        // arriving.
        espx::BodySmooth& sm = ss.get(e.index);
        const std::uint64_t now = now_frame;
        if (!sm.first_at) sm.first_at = now;
        const float appear = std::min(1.f, static_cast<float>(now - sm.first_at) / 90.f);

        // Mode 0 never looks at the mask, so a wrong observer bit cannot change
        // what is drawn - only mode 1 fades, only mode 2 hides.
        //
        // Dormant is a different signal from "unseen": the network has stopped
        // refreshing that body, so its position is where it *was*. Dimming it is
        // the difference between a stale box and a box that looks broken.
        const float alpha =
            ((cfg.vis_mode >= 1 && !e.visible) ? cfg.hidden_alpha : 1.f) *
            (e.dormant ? 0.62f : 1.f) * appear;
        const bool locked = (e.index == aim_index);
        // An unknown side is drawn in the teammate colour: it is never aimed at,
        // so painting it as an enemy would be a lie the aimbot does not act on.
        const float* main_col = locked ? cfg.target_color
                                       : ((e.friendly || !e.team_known) ? cfg.team_color
                                                                        : cfg.box_color);
        const ImU32 main = espx::col(main_col, alpha);

        const Vec3 raw_head = e.body_ok ? e.head : (e.origin + Vec3{ 0.f, 0.f, 72.f });
        // The feet are the origin, not the foot bones. Two reasons: origin is the
        // ground position the server moves, so it does not bob with the walk
        // animation, and it is always present. Using the lowest foot bone made the
        // bottom edge of the box rise and fall with the stride, which is most of
        // what "the box jitters" actually was.
        const Vec3 raw_feet = e.origin;

        // ---- temporal smoothing ----
        //
        // One EMA per component, in world space, covering the box *and* every
        // bone. Doing it in world space rather than in pixels means the two
        // cannot disagree: a pixel-space filter on the box plus a separate one on
        // the skeleton would drift apart the moment a body turned.
        const std::uint64_t dt = sm.at ? std::min<std::uint64_t>(120, now - sm.at) : 0;
        sm.at = now;

        Vec3 head_pos = raw_head, feet_pos = raw_feet;
        Vec3 bp[kBoneCount]{};
        bool b_ok[kBoneCount] = {};
        for (int i = 0; i < kBoneCount; ++i) {
            bp[i] = e.bones[i];
            b_ok[i] = e.bone_ok[i];
        }

        if (cfg.smooth_ms > 0.f) {
            // A respawn, a teleport or a body re-entering the frame after the
            // slot was reused is not motion and must not be smeared into a slide.
            const bool snap = !sm.init || dist_units(raw_head, sm.head) > espx::kSnapUnits;

            // Speed from the raw reads, not the filtered ones: the filter lags by
            // definition, and lags make a moving body look slow. One EMA on the
            // speed so a single noisy frame cannot unlock the filter on its own.
            const float moved = dt ? dist_units(raw_head, sm.last_raw) * 1000.f /
                                     static_cast<float>(dt) : 0.f;
            sm.last_raw = raw_head;
            if (snap) {
                sm.speed = 0.f;
                sm.speed_init = true;
            } else if (!sm.speed_init) {
                sm.speed = moved;
                sm.speed_init = true;
            } else {
                sm.speed += (moved - sm.speed) * 0.30f;
            }

            const float tau = espx::tau_for(sm.speed, cfg.smooth_ms);
            const float k = snap ? 1.f : espx::blend_alpha(dt, tau);

            sm.head = snap ? raw_head : sm.head + (raw_head - sm.head) * k;
            sm.foot = snap ? raw_feet : sm.foot + (raw_feet - sm.foot) * k;
            sm.init = true;
            head_pos = sm.head;
            feet_pos = sm.foot;

            const bool bsnap = snap || !sm.bone_init;
            const float bk = bsnap ? 1.f : k;
            for (int i = 0; i < kBoneCount; ++i) {
                if (!e.bone_ok[i]) continue;          // a lost bone is lost, not stale
                sm.bone[i] = bsnap ? e.bones[i] : sm.bone[i] + (e.bones[i] - sm.bone[i]) * bk;
                bp[i] = sm.bone[i];
                b_ok[i] = true;
            }
            sm.bone_init = true;
        }

        // Always the world position the ghost will reproject from, smoothing on or
        // off. With smoothing on these are already the filtered values.
        sm.head = head_pos;
        sm.foot = feet_pos;

        Vec2 head{}, feet{};
        const bool head_ok = cam.project(head_pos, head, w, h);
        const bool feet_ok = cam.project(feet_pos, feet, w, h);

        if (!head_ok || !feet_ok) {
            // Behind the camera: an edge arrow is the only honest way to say
            // "someone is over there" without drawing a box at a fake position.
            if (cfg.offscreen) {
                float sx = 0.f, sy = 0.f;
                if (espx::screen_dir(cam, e.origin, sx, sy))
                    espx::edge_arrow(dl, sx, sy, w, h,
                                     espx::col(main_col, alpha * 0.85f), espx::kRim);
            }
            continue;
        }

        const float height = feet.y - head.y;
        // 1.5 px, not 4. A player 100 m away on a 1080p screen is a five-pixel
        // sliver, and the old floor threw those away - which is a quiet way to
        // "not see all the players" on any open map. A sliver is still a target
        // and still worth a mark.
        if (!(height > 1.5f) || height > h * 8.f) continue;
        if (!espx::sane_point(head, w, h) && !espx::sane_point(feet, w, h)) continue;

        // How much the box actually moved this frame: the raw input versus what
        // was drawn. The two numbers side by side are the whole smoothing
        // argument, and they are readable in the panel instead of being a feeling.
        if (cfg.smooth_ms > 0.f) {
            Vec2 rp{};
            if (cam.project(raw_head, rp, w, h) && sm.px_init) {
                const float jr = std::sqrt((rp.x - sm.px_raw.x) * (rp.x - sm.px_raw.x) +
                                           (rp.y - sm.px_raw.y) * (rp.y - sm.px_raw.y));
                const float js = std::sqrt((head.x - sm.px_smooth.x) * (head.x - sm.px_smooth.x) +
                                           (head.y - sm.px_smooth.y) * (head.y - sm.px_smooth.y));
                if (jr < 220.f) {   // ignore the frame a body snaps back into place
                    ss.jitter_raw_px += (jr - ss.jitter_raw_px) * 0.06f;
                    ss.jitter_px += (js - ss.jitter_px) * 0.06f;
                }
            }
            sm.px_raw = rp;
            sm.px_smooth = head;
            sm.px_init = true;
        }

        // Width from height, at a fixed human proportion, and centred on the
        // projected body axis.
        //
        // It used to come from the world-space shoulder span. That span is a real
        // measurement, but it is a measurement of a body that *turns*: shoulders
        // are a lateral extent, so they shrink as a player faces away and the box
        // edges swung in and out with every mouse movement the enemy made. A fixed
        // fraction of the body's own height cannot do that, and the height is
        // already the most reliable number on screen.
        const float box_w = std::clamp(height * 0.46f, 3.f, w * 0.6f);
        const float cx = (head.x + feet.x) * 0.5f;
        const ImVec2 lo(cx - box_w * 0.5f, head.y);
        const ImVec2 hi(cx + box_w * 0.5f, feet.y);

        if (cfg.box) {
            if (cfg.box_fill) dl->AddRectFilled(lo, hi, espx::col(main_col, alpha * 0.10f));
            if (cfg.box_corner) {
                espx::corner_box(dl, lo, hi, main, cfg.outline ? espx::kRim : main, 1.9f);
            } else {
                if (cfg.outline) dl->AddRect(lo, hi, espx::kRim, 0.f, 0, 3.2f);
                dl->AddRect(lo, hi, main, 0.f, 0, 1.6f);
            }
        }

        if (cfg.skeleton) {
            // Project each bone at most once per body: the chain table reuses the
            // pelvis and spine3 joints, and every miss used to be recomputed.
            Vec2 sp[kBoneCount];
            bool sp_ok[kBoneCount] = {};
            const auto proj = [&](int b, Vec2& out) -> bool {
                if (b < 0 || b >= kBoneCount || !b_ok[b]) return false;
                if (!sp_ok[b]) {
                    if (!cam.project(bp[b], sp[b], w, h)) return false;
                    if (!espx::sane_point(sp[b], w, h)) return false;
                    sp_ok[b] = true;
                }
                out = sp[b];
                return true;
            };

            const ImU32 sc = espx::col(cfg.skel_color, alpha);
            const float base = cfg.skel_thick ? espx::stroke_for(height, cfg.skel_width)
                                              : 1.4f * cfg.skel_width;

            for (int ci = 0; ci < espx::kChainCount; ++ci) {
                const espx::Chain& ch = espx::kChains[ci];
                ImVec2 pts[6];
                bool ok[6] = {};

                for (int i = 0; i < ch.n; ++i) {
                    Vec2 p{};
                    if (!proj(ch.idx[i], p)) { ok[i] = false; continue; }
                    pts[i] = ImVec2(p.x, p.y);
                    ok[i] = true;

                    // A segment much longer than the body is a projection artefact,
                    // never anatomy - the longest real one is the pelvis-to-foot.
                    if (i > 0 && ok[i - 1]) {
                        const float dx = pts[i].x - pts[i - 1].x;
                        const float dy = pts[i].y - pts[i - 1].y;
                        if (dx * dx + dy * dy > height * height * 6.25f) ok[i] = false;
                    }
                }

                const float thick = std::max(0.9f, base * ch.weight);
                if (cfg.outline)
                    espx::chain_runs(dl, pts, ok, ch.n, espx::kRim, thick + 1.5f);
                espx::chain_runs(dl, pts, ok, ch.n, sc, thick);

                if (cfg.skel_joints) {
                    const float r = std::max(1.1f, thick * 0.85f);
                    for (int i = 0; i < ch.n; ++i) {
                        if (!ok[i]) continue;
                        // Skip the chain's shared root: it already has a dot from
                        // the chain that owns it, and two dots on one joint is
                        // just a fatter dot.
                        if (i == 0 && ci > 0) continue;
                        dl->AddCircleFilled(pts[i], r + 0.7f, espx::kRim);
                        dl->AddCircleFilled(pts[i], r, sc);
                    }
                }
            }
        }

        if (cfg.health) {
            const float frac = std::clamp(static_cast<float>(e.health) / 100.f, 0.f, 1.f);
            const float bar = height * frac;
            const float bw = std::clamp(height * 0.012f, 1.6f, 3.6f);
            const float x0 = lo.x - std::clamp(height * 0.045f, 5.f, 10.f);
            dl->AddRectFilled(ImVec2(x0, head.y), ImVec2(x0 + bw, feet.y), IM_COL32(0, 0, 0, 120));
            const ImU32 hc = cfg.hp_ramp ? espx::hp_ramp_color(e.health, alpha)
                                         : espx::col(cfg.health_color, alpha);
            dl->AddRectFilled(ImVec2(x0, feet.y - bar), ImVec2(x0 + bw, feet.y), hc);
        }

        if (cfg.hp_text) {
            char hp[16];
            std::snprintf(hp, sizeof hp, "%d", e.health);
            const float tw = ImGui::CalcTextSize(hp).x;
            const ImVec2 at(std::max(0.f, lo.x - tw - 5.f), head.y);
            dl->AddText(ImVec2(at.x + 1.f, at.y + 1.f), IM_COL32(0, 0, 0, 170), hp);
            dl->AddText(at, cfg.hp_ramp ? espx::hp_ramp_color(e.health, alpha)
                                        : espx::col(cfg.health_color, alpha), hp);
        }

        if (cfg.head_dot) {
            const float r = std::clamp(height * 0.022f, 2.0f, 4.2f);
            dl->AddCircleFilled(ImVec2(head.x, head.y), r + 1.f, espx::kRim);
            dl->AddCircleFilled(ImVec2(head.x, head.y), r, main);
        }

        if (cfg.snapline) {
            dl->AddLine(ImVec2(w * 0.5f, h), ImVec2(feet.x, feet.y),
                        espx::col(main_col, alpha * 0.55f), 1.f);
        }

        if (cfg.distance) {
            char buf[32];
            std::snprintf(buf, sizeof buf, "%dm", static_cast<int>(metres));
            const ImVec2 at(lo.x, feet.y + 3.f);
            dl->AddText(ImVec2(at.x + 1.f, at.y + 1.f), IM_COL32(0, 0, 0, 170), buf);
            dl->AddText(at, espx::col(cfg.skel_color, alpha * 0.95f), buf);
        }

        // On screen but inside the frame: nothing to add. Partly outside: the
        // border arrow still tells you which way the rest of the body is.
        if (cfg.offscreen &&
            (hi.x < 0.f || lo.x > w || hi.y < 0.f || lo.y > h)) {
            float sx = 0.f, sy = 0.f;
            if (espx::screen_dir(cam, e.origin, sx, sy))
                espx::edge_arrow(dl, sx, sy, w, h,
                                 espx::col(main_col, alpha * 0.85f), espx::kRim);
        }

        ++drawn;

        // Remember what was just drawn, so the next frame can bridge a gap.
        sm.have_box = true;
        sm.lo = lo;
        sm.hi = hi;
        sm.box_at = now;
        sm.box_frame = ss.frame;
        sm.box_alpha = alpha;
        for (int i = 0; i < 4; ++i) sm.box_col[i] = main_col[i];
    }

    // Bridge short dropouts. A body that was drawn and is now missing from the
    // snapshot - one failed read, a slot mid-recycle, a sparse refresh that
    // arrived between two server updates - is usually back within a few frames.
    // Vanishing for that gap is what flicker looks like.
    //
    // The old test required the body to have been drawn on the *immediately*
    // preceding frame, so the bridge covered exactly one frame and a two-frame
    // gap still blinked. Against real players on a 64 Hz server that happens
    // constantly, because the snapshot the overlay builds is not the one the
    // aim thread just built. Up to four missing frames is what a live server
    // actually produces.
    // A body that was drawn recently and is not in this frame's snapshot.
    //
    // Two very different things produce that: a one-frame read failure (a scalar
    // that came back zero, a bone array mid-write) and the server dropping the
    // body out of the networked set entirely. The first is a flicker and wants the
    // box bridged; the second is a real absence and wants an honest "last known
    // here" mark that then disappears.
    //
    // The ghost is reprojected from the last known *world* position every frame,
    // not re-used as stale pixels: a corner cache would stay pinned to a wall
    // after you turn, which is a box drawn on a place nobody is standing.
    if (cfg.box) {
        const std::uint64_t ghost = static_cast<std::uint64_t>(cfg.ghost_ms > 0.f ? cfg.ghost_ms : 0.f);
        for (espx::BodySmooth& s : ss.slot) {
            if (!s.have_box || s.box_frame >= ss.frame) continue;
            const std::uint64_t age = now_frame - s.box_at;
            const bool bridge = age <= 160;
            if (!bridge && !(ghost > 160 && age <= ghost)) continue;

            Vec2 gp{}, gf{};
            if (!cam.project(s.head, gp, w, h) || !cam.project(s.foot, gf, w, h)) continue;
            if (!espx::sane_point(gp, w, h) || !espx::sane_point(gf, w, h)) continue;

            const float gh = std::fabs(gf.y - gp.y);
            if (gh < 2.f) continue;
            const float gw = std::clamp(gh * 0.46f, 3.f, w * 0.6f);
            const float cx = (gp.x + gf.x) * 0.5f;
            const ImVec2 lo(cx - gw * 0.5f, std::min(gp.y, gf.y));
            const ImVec2 hi(cx + gw * 0.5f, std::max(gp.y, gf.y));

            if (bridge) {
                const float fade = 1.f - static_cast<float>(age) / 160.f;
                dl->AddRect(lo, hi,
                            espx::col(s.box_col, s.box_alpha * (0.20f + 0.45f * fade)),
                            0.f, 0, 1.4f);
            } else {
                const float f = 1.f - static_cast<float>(age - 160) /
                                      static_cast<float>(ghost - 160);
                dl->AddRect(lo, hi, espx::col(s.box_col, s.box_alpha * 0.22f * f),
                            0.f, 0, 1.0f);
            }
        }
    }
    return drawn;
}
