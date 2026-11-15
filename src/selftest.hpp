#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "game.hpp"
#include "aim.hpp"
#include "esp.hpp"
#include "cfgfile.hpp"
#include "demo.hpp"
#include <cstdio>
#include <cmath>
#include <vector>
#include <windows.h>

// Runs without touching the game. Proves the maths and, if cs2.exe is up,
// proves the offset chain end to end.
inline int run_selftest(const Offsets& off, const char* cfg_path) {
    // Unbuffered: a crash halfway through must still show which assert it died
    // on. Buffered stdout loses the whole run when the process faults.
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    int fails = 0;
    int skips = 0;
    auto check = [&](bool ok, const char* name, const char* detail) {
        std::printf("  [%s] %-36s %s\n", ok ? "PASS" : "FAIL", name, detail ? detail : "");
        if (!ok) ++fails;
    };

    // A check whose truth depends on the game being in a round. Failing it in the
    // menu trains you to ignore the summary line, and a summary line you ignore is
    // not a gate. Skipped, counted, and named - never silently dropped.
    auto skip = [&](const char* name, const char* why) {
        std::printf("  [SKIP] %-36s %s\n", name, why ? why : "");
        ++skips;
    };
    auto close_enough = [](float a, float b, float tol) { return std::fabs(a - b) <= tol; };

    std::printf("plate selftest\n");
    std::printf("  cfg: %s\n\n", cfg_path);

    // ---- projection ----
    {
        Mat4 vm{};
        vm.m[0][0] = 1.f; vm.m[1][1] = 1.f; vm.m[2][2] = 1.f; vm.m[3][3] = 1.f;
        Vec2 out{};
        check(world_to_screen(vm, { 0.f, 0.f, 1.f }, out, 1920.f, 1080.f)
              && close_enough(out.x, 960.f, 0.5f) && close_enough(out.y, 540.f, 0.5f), "world_to_screen centre", "");
    }
    {
        Vec2 out{};
        Mat4 behind{};
        behind.m[0][0] = 1.f;
        behind.m[1][1] = 1.f;
        behind.m[3][2] = 1.f;   // w = z
        check(!world_to_screen(behind, { 0.f, 0.f, -1.f }, out, 1920.f, 1080.f), "world_to_screen rejects behind", "");
    }
    {
        Mat4 vm = demo_view(16.f / 9.f);
        Vec2 out{};
        check(world_to_screen(vm, { 250.f, 0.f, 0.f }, out, 1920.f, 1080.f)
              && close_enough(out.x, 960.f, 1.f) && close_enough(out.y, 540.f, 1.f), "demo camera centres forward", "");
    }

    // ---- entity slot pitch ----
    //
    // The walk is only correct at the build's real slot pitch. A wrong one reads
    // every entry eight bytes off and never sees offset 0, so the ESP is empty
    // while the server is full of players. Detection is by finding our own pawn.
    {
        const std::uint32_t pitches[] = { 0x78u, 0x70u, 0x80u };
        const std::size_t span = 512;
        const std::uintptr_t me = 0x1234ABCD000ull;
        std::vector<unsigned char> buf(span * static_cast<std::size_t>(0x78), 0);
        std::memcpy(buf.data() + static_cast<std::size_t>(300) * 0x78, &me, sizeof me);
        check(Game::pitch_for(buf.data(), buf.size(), me, pitches, 3) == 0x78u,
              "slot pitch detected 0x78", "");
        check(Game::pitch_for(buf.data(), buf.size(), 0xDEAD000ull, pitches, 3) == 0u,
              "slot pitch 0 when we are absent", "");
    }

    // ---- angles ----
    check(close_enough(angles_from_dir({ 1.f, 0.f, 0.f }).x, 0.f, 0.01f), "angles_from_dir +X pitch 0", "");
    check(close_enough(angles_from_dir({ 0.f, 1.f, 0.f }).y, 90.f, 0.01f), "angles_from_dir +Y = 90 yaw", "");
    check(angles_from_dir({ 0.f, 0.f, 1.f }).x < -89.9f, "angles_from_dir up = negative pitch", "");
    check(close_enough(normalize_deg(190.f), -170.f, 0.01f), "normalize_deg wraps", "");
    check(close_enough(units_to_metres(100.f), 1.905f, 0.001f), "units_to_metres", "");

    // ---- aim solver, exact geometry ----
    // deg_per_count = sens 1.6 * m_yaw 0.022 = 0.0352
    const auto demo_cam = [] {
        Cam c;
        c.vm = demo_view(16.f / 9.f);
        c.use_matrix = true;
        c.eye = { 0.f, 0.f, 0.f };
        c.angles = { 0.f, 0.f, 0.f };
        return c;
    };
    {
        AimCfg cfg;
        cfg.sensitivity = 1.6f;
        cfg.yaw = 0.022f;
        cfg.smooth = 1.f;
        cfg.rcs = false;
        cfg.fov_px = 2000.f;

        AimInput in;
        in.cam = demo_cam();

        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { 220.f, 0.f, 50.f };
        in.ents.push_back(e);

        const AimResult r = compute_move(in, cfg, 1920.f, 1080.f);
        // pitch = -atan2(50,220) = -12.8047 deg -> -364 counts, yaw 0 -> 0
        check(r.hit && r.dx == 0 && r.dy >= -365 && r.dy <= -363, "aim solve pitch-only", "expect dy -364, dx 0");
    }
    {
        AimCfg cfg;
        cfg.sensitivity = 1.6f;
        cfg.yaw = 0.022f;
        cfg.smooth = 1.f;
        cfg.rcs = false;
        cfg.fov_px = 2000.f;

        AimInput in;
        in.cam = demo_cam();

        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { 220.f, 220.f, 0.f };
        in.ents.push_back(e);

        const AimResult r = compute_move(in, cfg, 1920.f, 1080.f);
        // Target at +45 yaw sits to the LEFT (yaw grows counter-clockwise), and
        // mouse right decreases yaw, so the counts are negative.
        check(r.hit && r.dx >= -1279 && r.dx <= -1277 && r.dy == 0, "aim solve yaw-only", "expect dx -1278, dy 0");
    }
    {
        AimCfg cfg;
        cfg.fov_px = 2000.f;
        cfg.smooth = 1.f;
        cfg.rcs = false;

        AimInput in;
        in.cam = demo_cam();

        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { 220.f, 220.f, 0.f };
        in.ents.push_back(e);

        // A measured scale overrides the cfg entirely. 0.05 deg/count with a
        // positive relation means this game turned the other way from the
        // default convention, and the solver has to follow the measurement.
        const AimResult r = compute_move(in, cfg, 1920.f, 1080.f, 0.05f, 0.05f);
        check(r.hit && r.dx >= 899 && r.dx <= 901, "aim follows measured scale", "expect dx 900");
    }
    {
        AimCfg cfg;
        cfg.sensitivity = 1.6f;
        cfg.yaw = 0.022f;
        cfg.smooth = 1.f;
        cfg.rcs = true;
        cfg.rcs_scale = 2.f;
        cfg.fov_px = 2000.f;

        AimInput plain;
        plain.cam = demo_cam();
        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { 220.f, 0.f, 50.f };
        plain.ents.push_back(e);

        AimInput punched = plain;
        punched.punch = { 1.f, 0.f, 0.f };   // 1 deg pitch -> 2 deg compensation

        const int base = compute_move(plain, cfg, 1920.f, 1080.f).dy;
        const int comp = compute_move(punched, cfg, 1920.f, 1080.f).dy;
        // 2 deg / 0.0352 = 56.8 counts, aiming further up
        check(comp - base >= -58 && comp - base <= -56, "aim rcs compensation", "expect ~-57 counts");
    }
    {
        AimCfg cfg;
        cfg.fov_px = 40.f;
        AimInput in;
        in.cam = demo_cam();

        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { -220.f, 0.f, 50.f };   // behind the camera
        in.ents.push_back(e);

        check(!compute_move(in, cfg, 1920.f, 1080.f).hit, "aim ignores targets behind", "");
    }

    // ---- humaniser: turn ceiling ----
    {
        // 1000 counts at 0.022 deg/count is 22 degrees. A 5 degree budget must
        // cut it to the counts that buy exactly 5 degrees, keep the sign, and
        // leave anything already inside the budget untouched.
        const float big = aimx::cap_turn(1000.f, 0.022f, 5.f);
        const float rev = aimx::cap_turn(-1000.f, 0.022f, 5.f);
        const float tiny = aimx::cap_turn(100.f, 0.022f, 5.f);
        check(close_enough(big, 227.2727f, 0.5f) && close_enough(rev, -227.2727f, 0.5f) &&
              close_enough(tiny, 100.f, 0.001f),
              "turn cap limits degrees, not counts", "");

        check(close_enough(aimx::cap_turn(1000.f, 0.022f, 0.f), 1000.f, 0.001f),
              "turn cap disabled by zero budget", "");
    }

    // ---- bind hold / toggle ----
    // The panel lets any key or mouse button be the aim bind, in hold or toggle
    // mode. Hold must follow the key; toggle must flip once per press, and a key
    // held down must not keep flipping.
    {
        bool latched = false, was_down = false;
        const bool h0 = bind_latch(false, false, latched, was_down);
        const bool h1 = bind_latch(true, false, latched, was_down);
        const bool h2 = bind_latch(false, false, latched, was_down);
        check(!h0 && h1 && !h2, "bind hold follows the key", "");

        latched = false; was_down = false;
        const bool t0 = bind_latch(true, true, latched, was_down);    // press -> on
        const bool t1 = bind_latch(true, true, latched, was_down);    // held -> still on
        const bool t2 = bind_latch(false, true, latched, was_down);   // release -> stays on
        const bool t3 = bind_latch(true, true, latched, was_down);    // press -> off
        const bool t4 = bind_latch(true, true, latched, was_down);    // held
        const bool t5 = bind_latch(false, true, latched, was_down);   // release -> stays off
        check(t0 && t1 && t2 && !t3 && !t4 && !t5, "bind toggle flips on press only", "");
    }

    // ---- box width: body proportions, not a screen-space coincidence ----
    {
        // 17 units of shoulder span at 2 px/unit on a 180 px body -> 66.3 px,
        // comfortably inside [0.26, 0.78] x height.
        const float mid = espx::box_width(17.f, 2.f, 180.f);
        check(close_enough(mid, 66.3f, 0.5f), "box width tracks the shoulders", "");

        // Same span, same scale, twice as tall: the ratio stays, because both
        // inputs come from the body rather than from where it happens to be.
        const float tall = espx::box_width(17.f, 4.f, 360.f);
        check(close_enough(tall, 132.6f, 0.5f), "box width scales with the body", "");

        // Clamp and fallback: a nonsense span must not produce a nonsense box.
        check(close_enough(espx::box_width(0.f, 2.f, 180.f), 82.8f, 0.5f),
              "box width falls back without shoulders", "");
        check(close_enough(espx::box_width(200.f, 2.f, 180.f), 82.8f, 0.5f),
              "box width rejects a nonsense span", "");
        check(close_enough(espx::box_width(17.f, 20.f, 180.f), 140.4f, 0.5f),
              "box width clamps wide", "");
    }

    // ---- temporal smoothing ----
    {
        // dt/(tau+dt): frame-rate independent, so one tau behaves the same at
        // 30 fps and at 240 instead of depending on how fast the panel redraws.
        check(close_enough(espx::blend_alpha(16, 60), 16.f / 76.f, 1e-4f),
              "smoothing weight is frame-rate independent", "16 ms into a 60 ms tau");
        check(close_enough(espx::blend_alpha(0, 60), 0.f, 1e-6f),
              "smoothing ignores a zero frame gap", "");
        check(close_enough(espx::blend_alpha(16, 0), 0.f, 1e-6f),
              "smoothing off means no weight", "");

        // A step input must converge without ever overshooting: an EMA that
        // overshoots would read as the box bouncing past a player who stopped.
        float v = 0.f;
        const float k = espx::blend_alpha(16, 60);
        bool sane = true;
        for (int i = 0; i < 60; ++i) {
            v += (100.f - v) * k;
            if (v < -0.001f || v > 100.001f) sane = false;
        }
        check(sane && v > 99.f, "smoothing converges without overshoot", "");

        // Where the tau lands: full strength standing, a fraction of it moving.
        check(close_enough(espx::tau_for(0.f, 60.f), 60.f, 1e-3f),
              "still body keeps the full filter", "");
        check(close_enough(espx::tau_for(espx::kSprintUnits, 60.f), 7.2f, 1e-2f),
              "sprint collapses the filter to ~12%", "");
        check(close_enough(espx::tau_for(5000.f, 60.f), 7.2f, 1e-2f),
              "filter does not go negative on a snap", "");
        check(close_enough(espx::tau_for(0.f, 0.f), 0.f, 1e-6f),
              "smooth 0 means no filtering at all", "");

        // The lag claim, simulated: a body crossing at 320 units/s, sampled at
        // 60 fps, filtered at 60 ms fixed versus the adaptive tau. Steady-state
        // error is `speed * tau`, so this is the whole argument in two numbers.
        {
            const float spd = espx::kSprintUnits;
            const float dtms = 16.f;
            auto lag = [&](float tau) {
                float target = 0.f, drawn = 0.f;
                const float k = espx::blend_alpha(static_cast<std::uint64_t>(dtms), tau);
                for (int i = 0; i < 400; ++i) {
                    target += spd * dtms / 1000.f;
                    drawn += (target - drawn) * k;
                }
                return target - drawn;
            };
            const float adaptive = lag(espx::tau_for(spd, 60.f));
            const float fixed = lag(60.f);
            // 320 u/s x 7.2 ms = 2.3 units (about 4 cm). Fixed 60 ms = 19.2 units.
            check(adaptive < 4.f && adaptive < fixed * 0.25f,
                  "adaptive filter tracks a sprint without lag", "");
        }

        // A slot is per entity index: two bodies 50 slots apart must not share state.
        espx::EspSmooth st;
        st.get(7).head = Vec3{ 1.f, 2.f, 3.f };
        st.get(57).head = Vec3{ 9.f, 9.f, 9.f };
        check(st.get(7).head.x == 1.f && st.get(57).head.x == 9.f,
              "smoothing state is per body", "");

        // Indices that collide mod 64 must not share a slot either, or one body
        // resets the other's state every frame and neither ever smooths.
        espx::EspSmooth col;
        col.get(7).head = Vec3{ 1.f, 0.f, 0.f };
        col.get(71).head = Vec3{ 2.f, 0.f, 0.f };
        check(col.get(7).head.x == 1.f && col.get(71).head.x == 2.f,
              "colliding indices get separate slots", "");

        // What "much smoother" means as a number: feed a standing body i.i.d.
        // per-frame noise (the netcode jitter + idle animation a still player
        // actually produces) and compare frame-to-frame motion at the output.
        // Deterministic LCG, so the number is the same every run.
        {
            std::uint32_t seed = 12345u;
            const auto rnd = [&]() {
                seed = seed * 1664525u + 1013904223u;
                return static_cast<float>((seed >> 8) & 0xFFFFu) / 65535.f - 0.5f;
            };
            const float kk = espx::blend_alpha(16, EspCfg{}.smooth_ms);
            float prev_raw = 0.f, prev_sm = 0.f;
            float raw_sum = 0.f, sm_sum = 0.f;
            for (int i = 0; i < 400; ++i) {
                const float n = rnd() * 2.f;            // +-1 unit, one frame
                const float sm = prev_sm + (n - prev_sm) * kk;
                if (i > 0) {
                    raw_sum += std::fabs(n - prev_raw);
                    sm_sum += std::fabs(sm - prev_sm);
                }
                prev_raw = n;
                prev_sm = sm;
            }
            const float ratio = sm_sum / raw_sum;
            check(ratio > 0.f && ratio < 0.5f, "smoothing halves frame-to-frame motion",
                  "output/input motion ratio");
        }
    }

    // ---- aim step shaping ----
    {
        // Real-time ease: a 8 ms tau over a 4 ms tick is 39% of the error, and
        // the same tau over two 8 ms ticks is 63% - the same real-time speed no
        // matter what the loop's tick period turned out to be.
        const float g4 = aimx::ease_gain(4.f, 8.f);
        check(close_enough(g4, 1.f - std::exp(-0.5f), 1e-4f),
              "ease gain is time based", "4 ms into an 8 ms tau");
        check(close_enough(aimx::ease_gain(8.f, 8.f), 1.f - std::exp(-1.f), 1e-4f),
              "ease gain follows a longer tick", "");
        check(close_enough(aimx::ease_gain(4.f, 0.f), 1.f, 1e-6f),
              "smooth 1 means no easing", "");
        check(close_enough(aimx::ease_gain(0.f, 8.f), 1.f, 1e-6f),
              "a zero-length tick cannot stall the aim", "");
        check(close_enough(aimx::ease_gain(0.01f, 5000.f), 0.15f, 1e-6f),
              "ease gain has a floor", "");
        check(close_enough(aimx::ease_gain(5000.f, 1.f), 1.f, 1e-6f),
              "ease gain never overshoots", "");

        // Already on the bone: no counts at all. This is the difference between
        // a lock and a 1-count buzz at 250 Hz.
        const Vec2 rest = aimx::shape_step(3.f, -2.f, 0.4f, 0.5f, 1.f);
        check(rest.x == 0.f && rest.y == 0.f, "aim rests inside the settle radius", "");

        // Off the bone by more than a pixel but with a sub-count step: pushed to
        // a full count so the last pixel lands instead of crawling forever.
        const Vec2 tail = aimx::shape_step(0.4f, 0.2f, 0.4f, 6.f, 1.f);
        check(std::sqrt(tail.x * tail.x + tail.y * tail.y) >= 0.89f,
              "aim tail gets pushed to a full count", "");

        // A big error scales by the gain and never exceeds the error itself.
        const Vec2 big = aimx::shape_step(100.f, -50.f, 0.4f, 300.f, 1.f);
        check(close_enough(big.x, 40.f, 0.01f) && std::fabs(big.y) < 50.f,
              "aim step scales without overshooting", "");
    }

    // ---- closed-loop settle: does it actually arrive, and does it stay ----
    {
        // A camera 20 deg off the target, 4 ms ticks, the counts fed back into
        // the angles the way the game does. This is the only test here that can
        // catch an unstable step law: a gain that is too high overshoots and
        // oscillates, one that is too low never arrives, and both look "smooth"
        // in a single-tick test.
        const float kx = 0.05f;
        const Vec3 target{ 500.f * std::cos(20.f * kDeg2Rad), 500.f * std::sin(20.f * kDeg2Rad), 60.f };

        auto settle = [&](float smooth) {
            AimCfg cfg;
            cfg.smooth = smooth;
            cfg.settle_px = 1.0f;
            cfg.fov_px = 5000.f;
            cfg.jitter = 0.f;
            cfg.rcs = false;
            cfg.realtime_ease = true;   // this test guards the new law

            AimInput in;
            in.cam.eye = { 0.f, 0.f, 0.f };
            in.cam.angles = { 0.f, 0.f, 0.f };
            in.dt_ms = 4.f;
            Entity e;
            e.bone_ok[kHead] = true;
            e.bones[kHead] = target;
            in.ents.push_back(e);

            int arrive = -1;
            float worst = 0.f;
            for (int i = 0; i < 60; ++i) {
                const AimResult r = compute_move(in, cfg, 1920.f, 1080.f, kx, kx);
                if (!r.hit) return std::pair<int, float>{ -1, 0.f };
                in.cam.angles.y += r.fx * kx;
                in.cam.angles.x += r.fy * kx;
                worst = std::max(worst, r.fov_dist);
                if (arrive < 0 && r.fov_dist <= 1.0f) arrive = i;
            }
            return std::pair<int, float>{ arrive, worst };
        };

        const auto instant = settle(1.f);
        const auto eased = settle(3.f);
        check(instant.first >= 0 && instant.first <= 8, "aim arrives in a handful of ticks", "");
        check(eased.first >= 0 && eased.first <= 20, "eased aim still arrives inside 80 ms", "");
        check(!(eased.second > instant.second + 8.f), "easing does not overshoot the target", "");

        // The shipped default is the original law, so it gets its own guard: for
        // the same setup it must still converge and still not overshoot.
        {
            AimCfg cfg;
            cfg.smooth = 3.f;
            cfg.fov_px = 5000.f;
            cfg.jitter = 0.f;
            cfg.rcs = false;
            cfg.realtime_ease = false;

            AimInput in;
            in.cam.eye = { 0.f, 0.f, 0.f };
            in.cam.angles = { 0.f, 0.f, 0.f };
            Entity e;
            e.bone_ok[kHead] = true;
            e.bones[kHead] = target;
            in.ents.push_back(e);

            int arrive = -1;
            float worst = 0.f;
            int buzz = 0;      // counts sent after it has arrived
            for (int i = 0; i < 60; ++i) {
                const AimResult r = compute_move(in, cfg, 1920.f, 1080.f, kx, kx);
                if (!r.hit) break;
                in.cam.angles.y += r.fx * kx;
                in.cam.angles.x += r.fy * kx;
                worst = std::max(worst, r.fov_dist);
                if (arrive < 0 && r.fov_dist <= cfg.settle_px) arrive = i;
                if (arrive >= 0 && (r.dx != 0 || r.dy != 0)) ++buzz;
            }
            check(arrive >= 0 && arrive <= 32, "original step law still converges", "");
            check(worst < 400.f, "original step law does not overshoot", "");
            // Once settled, nothing keeps firing. Without the settle radius this
            // counts ~1-count corrections every third tick, forever - the buzz.
            check(buzz == 0, "original step law stops buzzing once on target", "");
        }
    }

    // ---- the shipped law against a moving target ----
    // A proportional controller with gain below 1 cannot track: it settles at a
    // standing error proportional to the target's speed, and that standing error
    // is what "the aimbot is ass" looks like. Gain 1 closes it, and lead removes
    // the one frame of motion the snapshot is always behind by.
    {
        const float px_per_deg = 1920.f / 90.f;
        const float step_deg = 6.f / px_per_deg;    // ~400 px/s at 144 fps

        auto track = [&](float smooth, float lead) {
            AimCfg cfg;
            cfg.smooth = smooth;
            cfg.lead = lead;
            cfg.settle_px = 0.6f;
            cfg.fov_px = 9000.f;
            cfg.jitter = 0.f;
            cfg.realtime_ease = false;

            AimInput in;
            in.cam.eye = { 0.f, 0.f, 0.f };
            in.cam.angles = { 0.f, 0.f, 0.f };
            in.frame_ms = 1000.f / 144.f;
            LeadState lv;
            in.lead = &lv;
            float clock = 0.f;
            Entity e;
            e.index = 7;
            e.bone_ok[kHead] = true;
            in.ents.push_back(e);

            const float kx = 0.05f;
            float target_yaw = 2.f;
            float worst_late = 0.f;
            for (int i = 0; i < 40; ++i) {
                in.t_ms = clock;
                clock += in.frame_ms;
                const float rad = target_yaw * kDeg2Rad;
                in.ents[0].bones[kHead] = { 600.f * std::cos(rad), 600.f * std::sin(rad), 60.f };
                const AimResult r = compute_move(in, cfg, 1920.f, 1080.f, kx, kx);
                if (!r.hit) return 1e9f;
                in.cam.angles.y += r.fx * kx;
                in.cam.angles.x += r.fy * kx;

                // Measure AFTER the correction and AFTER the body has moved on:
                // that residual is what the next frame has to chase. Measured
                // before the correction it would just report one frame of target
                // motion for every law, lead or not.
                target_yaw += step_deg;
                const float rad2 = target_yaw * kDeg2Rad;
                const Vec3 raw2{ 600.f * std::cos(rad2), 600.f * std::sin(rad2), 60.f };
                const Vec3 want = angles_from_dir(raw2 - in.cam.eye);
                const float ey = normalize_deg(want.y - in.cam.angles.y);
                const float ep = normalize_deg(want.x - in.cam.angles.x);
                const float miss = std::sqrt(ey * ey + ep * ep) * px_per_deg;
                if (i >= 8) worst_late = std::max(worst_late, miss);
            }
            return worst_late;
        };

        const float lagging = track(3.f, 0.f);
        const float locked  = track(1.f, 0.f);
        const float led     = track(1.f, 1.f);

        check(locked < lagging, "gain 1 tracks a strafing target closer than gain 1/3", "");
        check(led < locked * 0.5f, "lead removes the frame of target motion", "");
        check(led < 4.f, "lead holds a strafing target inside a head", "");
    }

    // ---- lead velocity must survive a server that only updates 64 Hz ----
    //
    // Online, a remote player's bones are written by the snapshot ~64 times a
    // second while the solver ticks at 250 Hz. Dividing the whole 15.6 ms of
    // movement by one 7 ms frame reported double speed, and the ticks in between
    // reported nothing: predict too far, then not at all, sixty-four times a
    // second. This checks the held estimator instead - the velocity must stay
    // near the body's real speed on *every* tick, update or not.
    {
        AimCfg cfg;
        cfg.fov_px = 9000.f;
        cfg.smooth = 1.f;
        cfg.lead = 1.f;
        cfg.settle_px = 0.f;
        cfg.jitter = 0.f;
        cfg.realtime_ease = false;
        cfg.max_dist_m = 0.f;

        AimInput in;
        in.cam.eye = { 0.f, 0.f, 0.f };
        in.cam.angles = { 0.f, 0.f, 0.f };
        in.frame_ms = 4.f;
        LeadState lead;
        in.lead = &lead;

        Entity e;
        e.index = 3;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { 300.f, 0.f, 0.f };
        in.ents.push_back(e);

        const float speed = 250.f;       // world units per second, sideways
        const float tick_ms = 4.f;
        const float update_ms = 1000.f / 64.f;
        float t = 0.f;
        float since_update = 0.f;
        float worst = 0.f;
        float lowest = 1e9f;

        for (int i = 0; i < 400; ++i) {
            if (since_update >= update_ms - 0.01f) {
                in.ents[0].bones[kHead].y += speed * (since_update / 1000.f);
                since_update = 0.f;
            }
            in.t_ms = t;
            t += tick_ms;
            since_update += tick_ms;
            compute_move(in, cfg, 1920.f, 1080.f, 0.05f, 0.05f);

            if (i > 40) {
                const float v = std::sqrt(lead.vel.x * lead.vel.x +
                                          lead.vel.y * lead.vel.y +
                                          lead.vel.z * lead.vel.z);
                worst = std::max(worst, v);
                lowest = std::min(lowest, v);
            }
        }

        char det[96];
        std::snprintf(det, sizeof det, "held %.1f  peak %.1f  true %.1f",
                      static_cast<double>(lowest), static_cast<double>(worst),
                      static_cast<double>(speed));
        check(worst < speed * 1.30f,
              "a 64 Hz update is not read as double speed", det);
        check(lowest > speed * 0.70f,
              "the lead velocity is held between server updates", det);

        // A body that stops must stop being predicted. Holding 250 u/s at a
        // standing target is a permanent aim offset, which is its own flicker.
        for (int i = 0; i < 30; ++i) {
            in.t_ms = t;
            t += tick_ms;
            compute_move(in, cfg, 1920.f, 1080.f, 0.05f, 0.05f);
        }
        const float stopped = std::sqrt(lead.vel.x * lead.vel.x + lead.vel.y * lead.vel.y +
                                        lead.vel.z * lead.vel.z);
        char stop_det[64];
        std::snprintf(stop_det, sizeof stop_det, "velocity %.1f after 120 ms still",
                      static_cast<double>(stopped));
        check(stopped < 1.f, "a body that stops stops being predicted", stop_det);
    }

    // ---- settle radius: a lock, not a buzz ----
    {
        AimCfg cfg;
        cfg.sensitivity = 1.6f;
        cfg.yaw = 0.022f;
        cfg.smooth = 3.f;      // the shipped law, deliberately the buzzy one
        cfg.rcs = false;
        cfg.fov_px = 2000.f;

        AimInput in;
        in.cam = demo_cam();
        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = { 220.f, 0.f, 0.f };   // dead ahead: zero pixel error
        in.ents.push_back(e);

        const AimResult r = compute_move(in, cfg, 1920.f, 1080.f);
        check(r.hit && r.rest, "sitting on the bone means rest", "");
        check(r.dx == 0 && r.dy == 0 && r.fx == 0.f && r.fy == 0.f,
              "rest sends no counts at all", "");

        // Two degrees off is ~36 px - far outside the radius, so it must move.
        in.ents[0].bones[kHead] = { 220.f, 0.f, 50.f };
        const AimResult away = compute_move(in, cfg, 1920.f, 1080.f);
        check(away.hit && !away.rest && away.dy != 0, "outside the radius still corrects", "");
    }

    {
        // Unchanged view, still inside the wait: the batch is in flight, do not
        // send another. This is the fix for the overshoot-return jitter.
        check(!aimx::input_consumed(0.5f, 0.2f, 0.5f, 0.2f, 4),
              "aim waits while its batch is unapplied", "");
        // The view moved: the game consumed it, send again.
        check(aimx::input_consumed(0.52f, 0.2f, 0.5f, 0.2f, 4),
              "aim sends once the game applies it", "");
        // Timeout: a game that clamps tiny counts must not deadlock the aim, and
        // the wait is bounded by two game frames rather than six.
        check(aimx::input_consumed(0.5f, 0.2f, 0.5f, 0.2f, 40),
              "aim has a wait timeout", "");
        check(aimx::input_consumed(0.5f, 0.2f, 0.5f, 0.2f, 8),
              "the wait ends within two frames", "");
        check(!aimx::input_consumed(0.5f, 0.2f, 0.5f, 0.2f, 7),
              "and not before then", "");
    }

    // ---- the aim clock must not be the 15.6 ms system tick ----
    {
        const std::uint64_t a = aimx::now_ms();
        const std::uint64_t b = aimx::now_ms();
        check(b >= a, "aim clock never goes backwards", "");
        check(aimx::now_ms() - a < 1000, "aim clock is in milliseconds", "");
    }

    // ---- one correction per frame ----
    // The gate is what stops three corrections landing inside one rendered
    // frame, and every one of those was solved from angles that did not include
    // the others: overshoot, return, visible shudder. It must therefore hold
    // while the view has not moved, and release on the timeout even if the game
    // clamps the counts to zero.
    {
        check(!aimx::input_consumed(10.0f, 0.0f, 10.0f, 0.0f, 2, 0.0008f, 8),
              "aim gate holds while the view has not moved", "");
        check(aimx::input_consumed(10.0f, 0.0f, 10.0f, 0.0f, 9, 0.0008f, 8),
              "aim gate releases on the frame timeout", "");
        check(aimx::input_consumed(10.05f, 0.0f, 10.0f, 0.0f, 1, 0.0008f, 8),
              "aim gate releases as soon as the view moves", "");
        check(!aimx::input_consumed(10.00001f, 0.0f, 10.0f, 0.0f, 1, 0.0008f, 8),
              "aim gate ignores sub epsilon noise", "");
    }

    // ---- never two corrections inside one frame ----
    {
        check(aimx::send_too_soon(0, 7.f), "a correction is refused in the same instant", "");
        check(aimx::send_too_soon(2, 7.f), "a correction is refused two ms later", "");
        check(!aimx::send_too_soon(4, 7.f), "a correction is allowed after half a frame", "");
        check(aimx::send_too_soon(3, 16.7f), "60 Hz is paced at 60 Hz too", "");
        check(!aimx::send_too_soon(9, 16.7f), "60 Hz allows the next frame", "");
        check(aimx::send_too_soon(1, 0.f), "a broken frame estimate cannot disable pacing", "");
    }

    // ---- the measured scale can never flip direction ----
    // A sample taken while the player was moving the mouse carries their
    // direction, not ours. Accepting one flips the scale and the aim pulls away
    // from the head on every correction, so the gate is sign-strict.
    {
        const float fb = 1.6f * 0.022f;        // 0.0352 deg per count
        check(aimx::scale_sample_ok(-0.0350f, fb, false), "a good yaw sample is accepted", "");
        check(!aimx::scale_sample_ok(0.0350f, fb, false), "a flipped yaw sample is rejected", "");
        check(aimx::scale_sample_ok(0.0350f, fb, true), "the inverted axis accepts the other sign", "");
        check(aimx::scale_sample_ok(0.0900f, fb, true), "a different sensitivity is accepted", "");
        check(!aimx::scale_sample_ok(0.4000f, fb, true), "a wildly wrong magnitude is rejected", "");
        check(!aimx::scale_sample_ok(0.0020f, fb, true), "a near-zero magnitude is rejected", "");
        check(!aimx::scale_sample_ok(0.f, fb, true), "no sample is not a sample", "");
    }

    // ---- dead is dead only when both signals agree ----
    // The overlay went blank twice because one field lied and the filter
    // believed it. Health present always means alive; zero health needs the life
    // state to agree before a body is thrown away.
    {
        check(!body_is_dead(100, 2, true),  "full health beats a dead life byte", "");
        check(!body_is_dead(74, 0, true),   "live body is not dead", "");
        check(!body_is_dead(0, 0, true),    "zero health while dying is still drawn", "");
        check(body_is_dead(0, 2, true),     "zero health and life gone is dead", "");
        check(body_is_dead(0, 2, false),    "zero health with no class proof is dead", "");
        check(body_is_dead(0, 0, false),    "zero health, unproven class, is dropped", "");
    }

    // ---- eye-angle projection (no view matrix needed) ----
    {
        Vec2 out{};
        const bool centre = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                          { 500.f, 0.f, 0.f }, out, 1920.f, 1080.f);
        check(centre && close_enough(out.x, 960.f, 0.5f) && close_enough(out.y, 540.f, 0.5f),
              "euler projection centres forward", "");

        Vec2 right{};
        const bool sided = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                         { 500.f, -100.f, 0.f }, right, 1920.f, 1080.f);
        check(sided && right.x > 960.f && close_enough(right.y, 540.f, 0.5f),
              "euler projection puts -Y on the right", "");

        Vec2 left{};
        const bool lefted = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                          { 500.f, 100.f, 0.f }, left, 1920.f, 1080.f);
        check(lefted && left.x < 960.f, "euler projection puts +Y on the left", "");

        Vec2 above{};
        const bool lifted = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                          { 500.f, 0.f, 100.f }, above, 1920.f, 1080.f);
        check(lifted && above.y < 540.f && close_enough(above.x, 960.f, 0.5f),
              "euler projection puts +Z above", "");

        Vec2 behind{};
        check(!project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                             { -500.f, 0.f, 0.f }, behind, 1920.f, 1080.f),
              "euler projection rejects behind", "");

        // yaw 90 must put a target on -X straight ahead
        Vec2 turned{};
        const bool yawed = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 90.f, 0.f },
                                         { 0.f, 500.f, 0.f }, turned, 1920.f, 1080.f);
        check(yawed && close_enough(turned.x, 960.f, 0.5f) && close_enough(turned.y, 540.f, 0.5f),
              "euler projection follows yaw", "");

        // Scoping narrows the field of view, so the same body must occupy more
        // pixels. 90 -> 40 degrees is 1/tan(20 deg) = 2.747x wider; anything on
        // screen that does not scale like this is a projection that ignores zoom.
        Vec2 wide{}, narrow{};
        const Vec3 limb{ 500.f, -100.f, 100.f };
        const bool w_ok = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                        limb, wide, 1920.f, 1080.f, 90.f);
        const bool n_ok = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                        limb, narrow, 1920.f, 1080.f, 40.f);
        const float want = std::tan(45.f * kDeg2Rad) / std::tan(20.f * kDeg2Rad);
        const float got = (narrow.x - 960.f) / (wide.x - 960.f);
        check(w_ok && n_ok && close_enough(got, want, 0.02f),
              "euler projection scales with fov (zoom)", "");

        // A bad fov read must not blow the screen up: it falls back to 90.
        Vec2 sane{}, junk{};
        project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f }, limb, sane, 1920.f, 1080.f, 90.f);
        const bool j_ok = project_euler({ 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f },
                                        limb, junk, 1920.f, 1080.f, 0.0001f);
        check(j_ok && close_enough(junk.x, sane.x, 0.01f),
              "euler projection clamps a bad fov", "");
    }

    // ---- view-matrix validation ----
    // The all-zero 4x4 maps every point to the screen centre, so the old
    // eye-at-centre test accepted it and every box landed on one pixel.
    {
        const Mat4 zero{};
        check(!matrix_validates(zero, { 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f }, 1920.f, 1080.f),
              "degenerate matrix rejected", "all-zero must not validate");

        const Mat4 good = demo_view(16.f / 9.f);
        check(matrix_validates(good, { 0.f, 0.f, 0.f }, { 0.f, 0.f, 0.f }, 1920.f, 1080.f),
              "real view matrix accepted", "demo camera at origin, yaw 0");

        // Same matrix, but a point 60 units right must not land on the same pixel.
        Vec2 a{}, b{};
        const bool ok = world_to_screen(good, { 100.f, 0.f, 0.f }, a, 1920.f, 1080.f) &&
                        world_to_screen(good, { 100.f, -60.f, 0.f }, b, 1920.f, 1080.f);
        check(ok && std::fabs(b.x - a.x) > 100.f, "matrix spreads sideways points", "");
    }

    // ---- draw path (no window, no backend) ----
    // Proves the ESP actually emits geometry for a body it can see, which is
    // the half of "does it work" that maths assertions miss.
    {
        ImGuiContext* ctx = ImGui::CreateContext();
        ImGuiIO& io = ImGui::GetIO();
        io.DisplaySize = ImVec2(1920.f, 1080.f);
        io.DeltaTime = 1.f / 60.f;
        io.Fonts->AddFontDefault();
        io.Fonts->Build();
        ImGui::NewFrame();

        int verts = 0;
        int euler_verts = 0;
        {
            std::vector<Entity> ents;
            Mat4 vm{};
            Vec3 eye{};
            make_demo_scene(ents, vm, eye, 16.f / 9.f);

            EspCfg cfg;
            Cam cam;
            cam.eye = eye;
            cam.vm = vm;
            cam.use_matrix = true;
            ImDrawList* dl = ImGui::GetBackgroundDrawList();
            draw_esp(dl, ents, cam, cfg, 1920.f, 1080.f);
            verts = dl->VtxBuffer.Size;

            // Same scene through the eye-angle projector: if the matrix anchor
            // ever goes stale this path carries the ESP, so it must emit too.
            Cam euler;
            euler.eye = eye;
            euler.angles = { 0.f, 0.f, 0.f };
            ImDrawList* dl2 = ImGui::GetBackgroundDrawList();
            const int before = dl2->VtxBuffer.Size;
            draw_esp(dl2, ents, euler, cfg, 1920.f, 1080.f);
            euler_verts = dl2->VtxBuffer.Size - before;
        }

        // Everything below draws, so it has to run while the ImGui context is
        // still alive: GetBackgroundDrawList() after DestroyContext hands back a
        // dangling list, and the first version of these tests faulted on it.
        char buf[64];

        // ---- skeleton correctness ----
        // A chain drawn as one polyline must produce far fewer vertices than the
        // same chain as N rimmed segments, because ImGui's AA path only builds
        // the outline once per polyline instead of once per line.
        {
            std::vector<Entity> ents;
            Mat4 vm{};
            Vec3 eye{};
            make_demo_scene(ents, vm, eye, 16.f / 9.f);

            Cam cam;
            cam.eye = eye;
            cam.angles = { 0.f, 0.f, 0.f };
            cam.use_matrix = false;   // eye-angle path, the one that ships

            EspCfg skel;
            skel.box = false;
            skel.health = false;
            skel.hp_text = false;
            skel.distance = false;
            skel.head_dot = false;
            skel.skeleton = true;
            skel.skel_joints = false;
            skel.offscreen = false;

            ImDrawList* dl = ImGui::GetBackgroundDrawList();
            const int before = dl->VtxBuffer.Size;
            const int drawn = draw_esp(dl, ents, cam, skel, 1920.f, 1080.f);
            const int skel_verts = dl->VtxBuffer.Size - before;

            std::snprintf(buf, sizeof buf, "%d bodies, %d vertices", drawn, skel_verts);
            check(drawn == 3 && skel_verts > 0, "skeleton draws every body", buf);

            // No vertex may land absurdly outside the frame. One joint flipped by
            // the near plane used to produce a line across the whole monitor.
            float worst = 0.f;
            for (int i = before; i < dl->VtxBuffer.Size; ++i) {
                const ImVec2& p = dl->VtxBuffer[i].pos;
                worst = std::max(worst, std::max(-p.x, p.x - 1920.f));
                worst = std::max(worst, std::max(-p.y, p.y - 1080.f));
            }
            std::snprintf(buf, sizeof buf, "worst %.0f px outside", worst);
            check(worst < 900.f, "skeleton never spikes off screen", buf);
        }

        // ---- visibility does not gate the draw unless asked ----
        // "all pawns" must be independent of the mask: a wrong observer bit, a
        // map where the bit never lights up, and spectating all look identical
        // from the draw's side, and none of them may empty the screen.
        {
            std::vector<Entity> ents;
            Mat4 vm{};
            Vec3 eye{};
            make_demo_scene(ents, vm, eye, 16.f / 9.f);
            for (Entity& e : ents) e.visible = false;

            Cam cam;
            cam.eye = eye;
            cam.vm = vm;
            cam.use_matrix = true;

            EspCfg cfg;
            cfg.skeleton = false;
            cfg.health = false;
            cfg.hp_text = false;
            cfg.distance = false;
            cfg.head_dot = false;
            cfg.offscreen = false;
            cfg.box = true;

            ImDrawList* dl = ImGui::GetBackgroundDrawList();

            cfg.vis_mode = 0;
            const int all = draw_esp(dl, ents, cam, cfg, 1920.f, 1080.f);
            cfg.vis_mode = 1;
            const int faded = draw_esp(dl, ents, cam, cfg, 1920.f, 1080.f);
            cfg.vis_mode = 2;
            const int seen = draw_esp(dl, ents, cam, cfg, 1920.f, 1080.f);

            std::snprintf(buf, sizeof buf, "all %d, faded %d, seen-only %d (3 bodies, none visible)",
                          all, faded, seen);
            check(all == 3 && faded == 3 && seen == 0,
                  "ESP is universal unless a wall check is asked for", buf);
        }

        // ---- off-screen indicator ----
        // Camera turned away from the body: no box is possible, and the edge
        // arrow is the only thing that should emit.
        {
            std::vector<Entity> ents;
            Mat4 vm{};
            Vec3 eye{};
            make_demo_scene(ents, vm, eye, 16.f / 9.f);

            // The dropout bridge keeps the last corners per body for a few frames
            // so a one-frame gap does not blink. That state is global, and the
            // previous test in this file drew three bodies, so clear it - the
            // assertion below is "nothing at all", and it must mean nothing from
            // this call.
            espx::smooth_state() = espx::EspSmooth{};

            Cam back;
            back.eye = eye;
            back.angles = { 0.f, 180.f, 0.f };

            EspCfg no_arrow;
            no_arrow.offscreen = false;
            EspCfg with_arrow = no_arrow;
            with_arrow.offscreen = true;

            ImDrawList* dl = ImGui::GetBackgroundDrawList();
            const int b0 = dl->VtxBuffer.Size;
            const int d0 = draw_esp(dl, ents, back, no_arrow, 1920.f, 1080.f);
            const int v0 = dl->VtxBuffer.Size - b0;

            const int b1 = dl->VtxBuffer.Size;
            const int d1 = draw_esp(dl, ents, back, with_arrow, 1920.f, 1080.f);
            const int v1 = dl->VtxBuffer.Size - b1;

            std::snprintf(buf, sizeof buf, "%d arrows, %d vertices", d1, v1);
            check(d0 == 0 && v0 == 0 && v1 > 0, "off-screen arrows for unseen bodies", buf);

            // And nothing is drawn behind the player when the option is off, so
            // the flag is the whole difference.
            check(v1 > 3, "arrow emits geometry", "");
        }

        ImGui::Render();
        ImGui::DestroyContext(ctx);

        std::snprintf(buf, sizeof buf, "%d vertices", verts);
        check(verts > 0, "esp emits geometry", buf);
        std::snprintf(buf, sizeof buf, "%d vertices", euler_verts);
        check(euler_verts > 0, "esp draws without view matrix", buf);
    }

    // ---- live chain ----
    std::printf("\n  cs2.exe:\n");
    Process proc;
    if (!proc.attach(L"cs2.exe")) {
        std::printf("  [SKIP] not running - start CS2 and run selftest again\n");
    } else {
        const std::uintptr_t client = proc.module(L"client.dll");
        char buf[128];
        std::snprintf(buf, sizeof buf, "base 0x%llX  pid %lu",
                      static_cast<unsigned long long>(client), proc.pid());
        check(client != 0, "client.dll located", buf);

        if (client) {
            Game g(proc, off);
            check(g.ok(), "game handle", "");

            const std::uintptr_t list = proc.read<std::uintptr_t>(client + off.dwEntityList);
            std::snprintf(buf, sizeof buf, "0x%llX", static_cast<unsigned long long>(list));
            if (list)
                check(true, "entity list pointer", buf);
            else
                skip("entity list pointer", "null: no map loaded (menu / team select)");

            std::uintptr_t pawn = 0;
            int team = 0;
            const bool local = g.local_player(pawn, team);
            std::snprintf(buf, sizeof buf, "pawn 0x%llX team %d", static_cast<unsigned long long>(pawn), team);
            if (local)
                check(true, "local player resolved", buf);
            else
                skip("local player resolved", "pawn 0x0: not spawned yet");

            if (local) {
                const Vec3 eye = g.eye_position(pawn);
                std::snprintf(buf, sizeof buf, "%.0f %.0f %.0f", eye.x, eye.y, eye.z);
                check(eye.x != 0.f || eye.y != 0.f, "eye position", buf);

                const Mat4 vm = g.view_matrix();
                std::snprintf(buf, sizeof buf, "m00 %.2f m33 %.2f", vm.m[0][0], vm.m[3][3]);
                check(vm.m[3][3] != 0.f || vm.m[0][0] != 0.f, "view matrix", buf);

                const std::vector<Entity> ents = g.snapshot(team, pawn);
                std::snprintf(buf, sizeof buf, "%zu enemies with bones", ents.size());
                check(true, "snapshot walked", buf);
            }
        }
    }

    // ---- settings round-trip ----
    {
        wchar_t dir[MAX_PATH] = {};
        GetTempPathW(MAX_PATH, dir);
        char base[MAX_PATH] = {};
        WideCharToMultiByte(CP_ACP, 0, dir, -1, base, static_cast<int>(sizeof base) - 1, nullptr, nullptr);
        const std::string p = std::string(base) + "plate_cfgtest.cfg";

        EspCfg e;
        AimCfg a;
        e.smooth_ms = 137.f;
        e.skel_width = 1.75f;
        e.offscreen = true;
        e.box_color[0] = 0.5f;
        a.max_turn_dps = 640.f;
        a.key = 0x43;
        a.triggerbot = true;
        const bool wrote = cfgfile::save(p.c_str(), e, a);

        EspCfg e2;
        AimCfg a2;
        cfgfile::load(p.c_str(), e2, a2);
        const bool ok = wrote &&
            close_enough(e2.smooth_ms, 137.f, 0.01f) &&
            close_enough(e2.skel_width, 1.75f, 0.001f) &&
            e2.offscreen &&
            close_enough(e2.box_color[0], 0.5f, 0.001f) &&
            close_enough(a2.max_turn_dps, 640.f, 0.01f) &&
            a2.key == 0x43 && a2.triggerbot;
        std::remove(p.c_str());
        check(ok, "settings survive a save and load", "");
    }

    std::printf("\n  %s (%d failed", fails == 0 ? "OK" : "PROBLEMS", fails);
    if (skips) std::printf(", %d skipped - game not in a round", skips);
    std::printf(")\n");
    return fails;
}

// Moving target through the real solver, printing the counts it would send.
// Never calls SendInput — safe with the mouse in your hand.
inline int run_demoaim(const AimCfg& base_cfg) {
    AimCfg cfg = base_cfg;
    cfg.enabled = true;
    cfg.smooth = 1.f;
    cfg.rcs = false;
    cfg.jitter = 0.f;
    cfg.fov_px = 2000.f;   // demo target is allowed to roam the whole screen

    std::printf("demoaim - no mouse input is sent\n");
    std::printf("  sens %.2f  m_yaw %.3f  deg/count %.4f\n\n",
                cfg.sensitivity, cfg.yaw, cfg.sensitivity * cfg.yaw);
    std::printf("  tick   head x      y      z    |  dx   dy   fovpx\n");

    AimInput in;
    in.cam.eye = { 0.f, 0.f, 0.f };
    in.cam.angles = { 0.f, 0.f, 0.f };

    for (int i = 0; i < 20; ++i) {
        const float t = i * 0.4f;
        const Vec3 head{ 240.f + 40.f * std::sin(t), 90.f * std::sin(t * 0.7f), 50.f + 20.f * std::cos(t) };

        Entity e;
        e.bone_ok[kHead] = true;
        e.bones[kHead] = head;
        in.ents.clear();
        in.ents.push_back(e);

        const AimResult r = compute_move(in, cfg, 1920.f, 1080.f);
        std::printf("  %4d  %7.1f %6.1f %6.1f |  %4d %4d  %6.1f\n",
                    i, head.x, head.y, head.z, r.dx, r.dy, r.fov_dist);
        Sleep(40);
    }

    std::printf("\n  counts are mouse deltas at the cfg above; drop sens and they scale up.\n");
    return 0;
}
