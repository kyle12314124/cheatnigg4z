#pragma once
#include "game.hpp"
#include <windows.h>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <vector>

struct AimCfg {
    bool enabled = true;      // panel default on; still needs the aim key held
    bool rcs = false;         // the camera already carries the punch (recoil_cam)
    int  key = 0;             // 0 = either side button, else any virtual-key code
    bool key_toggle = false;  // false = hold to aim, true = press to latch
    int  bone = kHead;
    float fov_px = 280.f;      // acquisition radius, pixels from the crosshair
    float smooth = 1.f;          // frames to converge: 1 = full error every frame (a lock)
    float settle_px = 0.6f;      // inside this of the bone: send nothing, hold
    float lead = 1.f;            // frames of target motion to lead, 0 = aim at where it was
    bool realtime_ease = false;  // new step law; off = the original error/smooth
    float sensitivity = 1.60f;  // fallback only: measured live once the key is held
    float yaw = 0.022f;         // m_yaw
    float rcs_scale = 2.0f;     // weapon_recoil_scale
    float recoil_cam = 2.0f;    // punch * weapon_recoil_scale, same as the ESP
    float jitter = 0.f;         // +- counts added per tick
    int   tick_ms = 4;          // aim thread interval

    bool  visible_only = false; // true = only aim at pawns the engine says you see
    bool  invert_y = false;     // flip the vertical direction (inverted mouse in game)
    float max_dist_m = 0.f;     // 0 = unlimited: distance is not a target question

    // Demo-shape shaping. None of this changes where the crosshair ends up, only
    // how long it takes to get there - which is the part that is visible in a
    // demo forever. 0 disables each one.
    float reaction_ms = 0.f;      // wait before the first correction on a new target
    float max_turn_dps = 0.f;     // ceiling on crosshair speed, degrees per second
    int   trigger_variance_ms = 0; // random extra wait before each trigger click
    bool  triggerbot = false;   // click when the crosshair is on the target
    int   trigger_key = VK_XBUTTON2;  // triggerbot bind, same rule as key
    bool  trigger_toggle = false;
    float trigger_px = 6.f;     // how close to the bone counts as "on target"
    int   trigger_delay_ms = 25;  // ms between shots
    int   trigger_hold_ms = 35;   // how long the click stays down
};

// A bind without a table: any virtual key, including mouse buttons, because
// GetAsyncKeyState covers VK_LBUTTON..VK_XBUTTON2 with the same call. 0 is kept
// as "either side button" so an old config still means what it did.
inline bool bind_down(int vk) {
    if (vk == 0)
        // Left alt rides along with the side buttons so an untouched config is
        // still testable on a mouse with no thumb buttons - "the aimbot is not
        // locking" with a default bind that hardware cannot produce is not a bug
        // report, it is a missing button.
        return (GetAsyncKeyState(VK_XBUTTON1) & 0x8000) || (GetAsyncKeyState(VK_XBUTTON2) & 0x8000) ||
               (GetAsyncKeyState(VK_LMENU) & 0x8000);
    return (GetAsyncKeyState(vk) & 0x8000) != 0;
}

// hold: active while the bind is down. toggle: every fresh press flips a latch.
// Pure form so the state machine can be tested without a keyboard.
inline bool bind_latch(bool down, bool toggle, bool& latched, bool& was_down) {
    if (!toggle) {
        was_down = down;
        latched = down;
        return down;
    }
    if (down && !was_down) latched = !latched;
    was_down = down;
    return latched;
}

inline bool bind_active(int vk, bool toggle, bool& latched, bool& was_down) {
    return bind_latch(bind_down(vk), toggle, latched, was_down);
}

// Human name for a bind, for the panel. Written into a caller buffer so the
// render loop does not allocate.
inline void key_label(int vk, char* out, std::size_t n) {
    if (!out || !n) return;
    if (vk == 0) { std::snprintf(out, n, "side button / left alt"); return; }

    switch (vk) {
        case VK_LBUTTON:  std::snprintf(out, n, "mouse1"); return;
        case VK_RBUTTON:  std::snprintf(out, n, "mouse2"); return;
        case VK_MBUTTON:  std::snprintf(out, n, "mouse3"); return;
        case VK_XBUTTON1: std::snprintf(out, n, "mouse4"); return;
        case VK_XBUTTON2: std::snprintf(out, n, "mouse5"); return;
        case VK_SHIFT: case VK_LSHIFT: case VK_RSHIFT: std::snprintf(out, n, "shift"); return;
        case VK_CONTROL: case VK_LCONTROL: case VK_RCONTROL: std::snprintf(out, n, "ctrl"); return;
        case VK_MENU: case VK_LMENU: case VK_RMENU: std::snprintf(out, n, "alt"); return;
        case VK_SPACE:   std::snprintf(out, n, "space"); return;
        case VK_TAB:     std::snprintf(out, n, "tab"); return;
        case VK_CAPITAL: std::snprintf(out, n, "caps"); return;
        case VK_RETURN:  std::snprintf(out, n, "enter"); return;
        case VK_ESCAPE:  std::snprintf(out, n, "esc"); return;
        case VK_INSERT:  std::snprintf(out, n, "insert"); return;
        case VK_DELETE:  std::snprintf(out, n, "delete"); return;
        case VK_HOME:    std::snprintf(out, n, "home"); return;
        case VK_END:     std::snprintf(out, n, "end"); return;
        case VK_PRIOR:   std::snprintf(out, n, "page up"); return;
        case VK_NEXT:    std::snprintf(out, n, "page down"); return;
        case VK_UP:      std::snprintf(out, n, "up"); return;
        case VK_DOWN:    std::snprintf(out, n, "down"); return;
        case VK_LEFT:    std::snprintf(out, n, "left"); return;
        case VK_RIGHT:   std::snprintf(out, n, "right"); return;
        default: break;
    }
    if (vk >= VK_F1 && vk <= VK_F24) { std::snprintf(out, n, "f%d", vk - VK_F1 + 1); return; }
    if (vk >= 'A' && vk <= 'Z') { std::snprintf(out, n, "%c", static_cast<char>(vk)); return; }
    if (vk >= '0' && vk <= '9') { std::snprintf(out, n, "%c", static_cast<char>(vk)); return; }
    if (vk >= VK_NUMPAD0 && vk <= VK_NUMPAD9) {
        std::snprintf(out, n, "num%d", vk - VK_NUMPAD0);
        return;
    }
    std::snprintf(out, n, "vk 0x%02X", vk);
}

// First key or mouse button currently down, 0 for none. The panel uses it to
// capture a bind; the two mouse buttons that armed the capture are ignored for
// a moment so the click that opened it is not swallowed.
inline int poll_any_key(std::uint64_t armed_at) {
    const bool skip_click = GetTickCount64() - armed_at < 300;
    for (int vk = 1; vk < 255; ++vk) {
        if (skip_click && (vk == VK_LBUTTON || vk == VK_RBUTTON)) continue;
        if (GetAsyncKeyState(vk) & 0x8000) return vk;
    }
    return 0;
}

// Velocity for the lead, measured from *when the point actually changed*.
//
// This is the difference between a bot match and a real one, and it is why the
// aim only flicked against real players.
//
// A remote player's bones are written by the server's snapshot: 64 times a
// second online, 128 on a faceit server. The solver ticks at 250 Hz and the game
// renders faster than both. So three ticks out of four see the *same* bone
// position - delta zero - and the fourth sees the whole 15.6 ms of movement.
// Dividing that delta by one 7 ms frame reports double the real speed, and the
// tick after it divides zero by 7 ms and reports nothing at all. The crosshair
// predicts twice as far as the body will travel, then stops predicting: a flick,
// sixty-four times a second, in the same direction every time.
//
// A bot on a listen server moves on every single frame, which is exactly why the
// same code felt fine there.
//
// So: divide by the gap between two *different* points, and hold the last
// velocity while the bones sit still. A stair becomes a ramp.
struct LeadState {
    Vec3  pt{};         // last point seen for `index`
    Vec3  vel{};        // world units per second, held between server updates
    int   index = -1;
    float at = 0.f;     // ms, when `pt` last changed
    bool  has = false;
};

// Everything the solver needs, with no process behind it. Lets the same maths
// run against the demo scene and against the live game.
struct AimInput {
    Cam cam{};
    Vec3 punch{};
    std::vector<Entity> ents;
    float dt_ms = 0.f;   // real time since the last tick; 0 = assume cfg.tick_ms

    // Lead. `lead` is caller-owned and updated in place, so the velocity survives
    // between ticks; `t_ms` is the clock that samples it (0 = the wall clock).
    LeadState* lead = nullptr;
    float t_ms = 0.f;
    float frame_ms = 7.f;
};

struct AimResult {
    bool hit = false;
    bool rest = false;  // already inside the settle radius: hold, send nothing
    int dx = 0;
    int dy = 0;
    float fx = 0.f;   // unrounded counts - keep the remainder or small
    float fy = 0.f;   // corrections under one count never move the mouse
    float fov_dist = 0.f;
    int index = -1;   // entity index chosen, for target stickiness
    Vec3 point{};     // the world point that was aimed at, for next frame's lead
};

// Sub-count remainder carried between ticks. Without it, smooth=4 on a small
// angle error rounds to zero every tick and the aimbot sits there holding the
// key doing nothing.
//
// yaw_per_dx / pitch_per_dy are measured live: send a known count, read how far
// the view actually turned. That kills two failure modes at once - a wrong sens
// entry in the cfg, and not having to trust a sign convention that sends the
// crosshair the wrong way.
struct AimState {
    float rx = 0.f;
    float ry = 0.f;

    float yaw_per_dx = 0.f;     // signed degrees of yaw per mouse count
    float pitch_per_dy = 0.f;   // signed degrees of pitch per mouse count
    float last_pitch = 0.f;
    float last_yaw = 0.f;
    int   accum_dx = 0;         // counts sent since the last angle change we saw
    int   accum_dy = 0;
    int   samples = 0;
    bool  primed = false;

    int   target_index = -1;    // sticky target

    // Last solve, published for the panel so "is it working" is readable
    // without a debugger.
    float last_dx = 0.f;
    float last_dy = 0.f;
    float last_px = 0.f;
    int   last_index = -1;
    LeadState lead;             // velocity estimator that feeds the lead
    int   ents_n = 0;           // bodies the solver actually received this tick

    // Triggerbot click state.
    bool  trig_down = false;
    std::uint64_t trig_at = 0;

    // Hold/toggle bookkeeping for the two binds.
    bool aim_latched = false;
    bool aim_was_down = false;
    bool trig_latched = false;
    bool trig_was_down = false;

    std::uint64_t snap_at = 0;   // last time the aim solver rebuilt its entity list

    // Acquisition and pacing state for the humaniser.
    int   acquire_index = -1;
    std::uint64_t acquire_at = 0;
    std::uint64_t tick_at = 0;
    int   trig_extra = 0;        // randomised add-on for the current click

    // The angles as they were when we last sent counts, and when. Used to tell
    // "the game has applied my input" from "it has not yet", so a second
    // correction is not stacked on top of an unapplied one.
    float sent_yaw = 0.f;
    float sent_pitch = 0.f;
    std::uint64_t sent_at = 0;
    bool  sent_ok = false;

    // How far apart the game's frames are, measured from the angle stream: a
    // frame is any tick where the raw view actually changed. This is the only
    // number that matters for pacing, because the engine applies mouse counts
    // once per rendered frame - not once per tick of this loop. A fixed timeout
    // is either shorter than one frame on a 144 Hz monitor (two corrections
    // land in one frame, the second computed from angles that do not include
    // the first: overshoot, return, visible shudder) or longer than one on a
    // 60 Hz one (a correction arrives a frame late, felt as mush).
    std::uint64_t frame_at = 0;
    float frame_ms = 6.9f;
    float prev_raw_yaw = 0.f;
    float prev_raw_pitch = 0.f;
    bool  prev_raw_ok = false;
};

namespace aimx {

inline void move_mouse(int dx, int dy) {
    INPUT in{};
    in.type = INPUT_MOUSE;
    in.mi.dx = dx;
    in.mi.dy = dy;
    in.mi.dwFlags = MOUSEEVENTF_MOVE;
    SendInput(1, &in, sizeof in);
}

inline void click(bool down) {
    INPUT in{};
    in.type = INPUT_MOUSE;
    in.mi.dwFlags = down ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_LEFTUP;
    SendInput(1, &in, sizeof in);
}

// Millisecond clock with real resolution.
//
// GetTickCount64 advances in ~15.6 ms steps. Every timing decision in the aim
// loop - the input-consumed gate, max_turn_dps, the reaction delay, the snapshot
// refresh - was reading that clock, so a 4 ms loop saw the same timestamp for
// three or four ticks and then a 16 ms jump. Corrections arrived in clumps
// separated by dead ticks: that is the stutter, and it is self-inflicted.
//
// The performance counter is a free read and is monotonic; the division is once
// per tick.
inline std::uint64_t now_ms() {
    static LARGE_INTEGER freq{};
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq);
    LARGE_INTEGER c{};
    QueryPerformanceCounter(&c);
    return static_cast<std::uint64_t>(c.QuadPart * 1000 / freq.QuadPart);
}

inline int lcg(int& state) {
    state = state * 1103515245 + 12345;
    return (state >> 16) & 0x7FFF;
}

// Does a measured degrees-per-count sample agree with the configured scale?
//
// The sign is not negotiable. The axis direction is fixed by the engine, so a
// sample that reports the opposite direction is not evidence about the axis - it
// is the player's own mouse movement inside the measurement window. Accepting one
// of those flips the scale and sends every subsequent correction away from the
// target, which is the "it flicks away" report.
//
// The magnitude band is a factor of three either way: anything outside that is a
// different bug (a wrong sensitivity in the box, a scoped weapon, a broken
// readback) and adopting it would make the aim miss by the same factor.
inline bool scale_sample_ok(float v, float fallback, bool positive) {
    if (v == 0.f) return false;
    if ((v > 0.f) != positive) return false;
    const float m = std::fabs(v);
    const float fb = std::fabs(fallback);
    if (!(fb > 0.f)) return false;
    return m > fb * 0.35f && m < fb * 3.0f;
}

// A correction may not go out twice inside half a rendered frame.
//
// The gate that waits for the view to move is necessary but not sufficient: when
// the player is moving the mouse, the view moves for *their* reason, the gate
// opens early, and a second full-error correction goes out inside the same frame.
// Two of those is a 2x move - the crosshair jumps past the head and comes back.
// Half a frame of silence cannot be fooled by anybody's mouse.
inline bool send_too_soon(std::uint64_t since_ms, float frame_ms) {
    const float f = frame_ms < 4.f ? 4.f : (frame_ms > 30.f ? 30.f : frame_ms);
    return since_ms * 2 < static_cast<std::uint64_t>(f + 0.5f);
}

// Ceiling on how far the crosshair may travel in one tick, expressed in counts
// because that is what gets sent to the mouse. A 180 flick in 8 ms is the single
// most obvious thing in a demo; a cap of ~700 deg/s still beats every human
// wrist while never looking like a teleport. max_deg <= 0 means no cap.
inline float cap_turn(float counts, float deg_per_count, float max_deg) {
    if (max_deg <= 0.f || counts == 0.f || deg_per_count == 0.f) return counts;
    const float deg = counts * deg_per_count;
    if (std::fabs(deg) <= max_deg) return counts;
    return (deg > 0.f ? max_deg : -max_deg) / deg_per_count;
}

// Exponential approach gain for a real time step. tau <= 0 means "no easing",
// which is what smooth = 1 means.
//
// Two clamps, both deliberate: a tick so short it would barely move still gets
// 15% (otherwise the correction stalls completely on a machine with a fast
// clock), and a tick so long the maths would ask for more than the whole error
// gets exactly the whole error (never overshoot the bone).
inline float ease_gain(float dt_ms, float tau_ms) {
    if (!(tau_ms > 0.f)) return 1.f;
    if (!(dt_ms > 0.f)) return 1.f;
    const float g = 1.f - std::exp(-dt_ms / tau_ms);
    return g < 0.15f ? 0.15f : (g > 1.f ? 1.f : g);
}

// One tick of correction, in mouse counts.
//
// This replaces "error / smooth" per tick, which had three separate feel
// problems that all showed up as "the aim is mushy but also twitchy":
//
//   - error/3 forever: the crosshair arrives *near* the head and then noses in,
//     because a 1.5 count error becomes 0.5, rounds to 0, and stays forever.
//     Anything under a count that is still pointing at a target more than a pixel
//     off is now pushed to a full count, so the last pixel actually lands.
//   - the divisor was per tick, not per millisecond: a delayed tick (the entity
//     scan runs on this same thread) silently slowed the aim down in real time.
//   - inside `settle_px` of the bone the answer is zero, full stop. A standing
//     target used to get a 1-count correction every 4 ms, which is a visible buzz
//     rather than a lock.
inline Vec2 shape_step(float ex, float ey, float gain, float fov_px, float settle_px) {
    if (fov_px <= settle_px) return Vec2{ 0.f, 0.f };

    float x = ex * gain;
    float y = ey * gain;
    const float len = std::sqrt(x * x + y * y);
    if (len > 0.f && len < 0.9f) {
        const float s = 0.9f / len;
        x *= s;
        y *= s;
    }
    return Vec2{ x, y };
}

// Has the game applied the batch we sent last time?
//
// The game consumes mouse input on its own frame (~7-16 ms). Our loop runs at
// 4 ms, so without this gate three or four corrections land inside one game
// frame, each computed from angles that do not yet include the ones already
// sent. The solver then sees the same error again, corrects again, and the view
// overshoots and comes back - which is the jitter.
//
// "Consumed" is observable: the view angle moved from what it was when we sent.
// The timeout is the escape hatch for a game that clamps tiny inputs to zero, so
// waiting forever is not possible.
inline bool input_consumed(float yaw, float pitch, float sent_yaw, float sent_pitch,
                           std::uint64_t since_ms, float eps = 0.0008f,
                           std::uint64_t timeout_ms = 8) {
    if (since_ms >= timeout_ms) return true;
    return std::fabs(yaw - sent_yaw) > eps || std::fabs(pitch - sent_pitch) > eps;
}

} // namespace aimx

inline AimResult compute_move(const AimInput& in, const AimCfg& cfg, float w, float h,
                              float yaw_per_dx = 0.f, float pitch_per_dy = 0.f,
                              int prefer_index = -1) {
    AimResult r;
    const float cx = w * 0.5f;
    const float cy = h * 0.5f;

    const Entity* best = nullptr;
    float best_d = cfg.fov_px;

    // Stickiness: two enemies either side of the crosshair flip the choice every
    // tick, which reads as a jitter between two heads. Keep the last target while
    // it is still near, and only take a new one when it is clearly closer.
    const Entity* keep = nullptr;
    float keep_d = cfg.fov_px * 1.4f;
    Vec3 keep_pt{};
    Vec3 best_pt{};

    for (const Entity& e : in.ents) {
        if (cfg.bone < 0 || cfg.bone >= kBoneCount) continue;
        if (cfg.visible_only && !e.visible) continue;
        if (cfg.max_dist_m > 0.f && units_to_metres(dist_units(in.cam.eye, e.origin)) > cfg.max_dist_m) continue;

        // Head aims at the derived top of the body, which is the actual hitbox
        // rather than whatever the index table calls bone 6.
        const bool use_head = (cfg.bone == kHead) && e.body_ok;
        if (!use_head && !e.bone_ok[cfg.bone]) continue;
        const Vec3 point = use_head ? e.head : e.bones[cfg.bone];

        Vec2 px{};
        if (!in.cam.project(point, px, w, h)) continue;
        const float d = std::sqrt((px.x - cx) * (px.x - cx) + (px.y - cy) * (px.y - cy));
        if (e.index == prefer_index && d < keep_d) { keep = &e; keep_d = d; keep_pt = point; }
        if (d < best_d) { best_d = d; best = &e; best_pt = point; }
    }

    if (keep) { best = keep; best_pt = keep_pt; }
    if (!best) return r;

    // Lead. One frame of target motion is not free: a strafing player covers
    // ~2 units at 250 u/s and a 7 ms frame, and at 40 m that is several pixels -
    // more than a head. Aiming at the point the snapshot reported therefore
    // leaves a standing offset exactly the size of one frame of movement, no
    // matter how perfect the gain is, because the counts are applied after the
    // body has already moved.
    //
    // Velocity is a finite difference against the same point last frame, which
    // needs no history buffer and cannot smear across a target switch. Clamped,
    // because a respawn or a slot recycle is a teleport and predicting 2000 u/s
    // for one frame would fling the crosshair.
    Vec3 aim_pt = best_pt;
    if (cfg.lead > 0.f && in.lead) {
        LeadState& L = *in.lead;
        const float now = (in.t_ms > 0.f) ? in.t_ms : static_cast<float>(aimx::now_ms());
        const float fs = (in.frame_ms > 1.f ? in.frame_ms : 7.f) / 1000.f;

        if (!L.has || L.index != best->index) {
            L.index = best->index;
            L.pt = best_pt;
            L.vel = {};
            L.at = now;
            L.has = true;
        } else {
            const Vec3 d = best_pt - L.pt;
            const float step = std::sqrt(d.x * d.x + d.y * d.y + d.z * d.z);
            const float gap = now - L.at;

            if (step > 0.02f) {
                // An index is a slot, and a slot gets reused. If the point that
                // "belongs" to this index moved further than a body can run, it is
                // not this body - it is the previous occupant. Predicting from
                // that flings the crosshair sideways for one frame.
                if (step < 40.f && gap > 0.5f && gap < 150.f) {
                    const float gs = gap / 1000.f;
                    Vec3 v = d / gs;
                    const float speed = step / gs;
                    const float kMaxSpeed = 900.f;   // past any player, short of a teleport
                    if (speed > kMaxSpeed) v = v * (kMaxSpeed / speed);
                    L.vel = v;
                } else {
                    L.vel = {};        // teleport, or a read that stalled for too long
                }
                L.pt = best_pt;
                L.at = now;
            } else if (gap > 60.f) {
                // 60 ms of silence is nearly four missed snapshots. A body that
                // was moving produces an update every 15.6 ms online, so this is
                // a body that stopped - and holding the old velocity would aim
                // ahead of a standing target for as long as the memory lasted.
                L.vel = {};
            }
        }

        if (L.vel.x != 0.f || L.vel.y != 0.f || L.vel.z != 0.f) {
            aim_pt = best_pt + L.vel * (fs * cfg.lead);
        }
    }

    const Vec3 want = angles_from_dir(aim_pt - in.cam.eye);
    float dpitch = normalize_deg(want.x - in.cam.angles.x);
    float dyaw   = normalize_deg(want.y - in.cam.angles.y);

    // Distance in pixels from the crosshair to the point we actually aim at.
    //
    // This must be the leaded point, not the raw one. Measured to the raw point,
    // a leading solver looks "already on target" every frame - the crosshair is
    // level with where the body was - and the settle radius then stops exactly
    // the correction that would have kept up with it. The result is a crosshair
    // that alternates between dead on and one frame behind: a 6 px shake at half
    // the frame rate.
    float aim_d = best_d;
    {
        const float halfw = w * 0.5f, halfh = h * 0.5f;
        Vec2 px{};
        if (in.cam.project(aim_pt, px, w, h)) {
            const float ax = px.x - halfw, ay = px.y - halfh;
            aim_d = std::sqrt(ax * ax + ay * ay);
        }
    }

    if (cfg.rcs) {
        dpitch -= in.punch.x * cfg.rcs_scale;
        dyaw   -= in.punch.y * cfg.rcs_scale;
    }

    // Signs matter as much as the magnitude, and they are NOT something to
    // discover at runtime.
    //
    // The direction used to be learned from measured samples, on the theory that a
    // player with an inverted axis would be handled for free. In practice a single
    // contaminated sample - the user is holding the bind and moving the mouse at
    // the same time, so the observed turn is mostly *their* input - could flip the
    // sign of the scale, and a flipped scale sends the crosshair away from the
    // head on every correction. That is the "it flicks away" report, and tuning
    // cannot recover it: the direction is simply wrong.
    //
    // So the caller only offers a *magnitude* now. The fallback below fixes the
    // direction, `aim_tick` rejects any learned sample whose sign disagrees with
    // it, and `cfg.invert_y` covers the one legitimate way to want the other way.
    const float base = cfg.sensitivity * cfg.yaw;
    const float want_kx = -std::fabs(base);
    const float want_ky = cfg.invert_y ? -std::fabs(base) : std::fabs(base);
    const float kx = yaw_per_dx   != 0.f ? yaw_per_dx   : want_kx;
    const float ky = pitch_per_dy != 0.f ? pitch_per_dy : want_ky;
    if (std::fabs(kx) <= 0.0001f || std::fabs(ky) <= 0.0001f) return r;

    // How much of the remaining error goes out this frame.
    //
    // `smooth` is frames-to-converge, not a magic divisor. 1 means the whole
    // error, every frame - which is what a lock looks like: one correction, then
    // nothing, because the next frame's error is inside the settle radius.
    //
    // It used to default to 3, and that was the bug behind "the aimbot is ass".
    // A fixed 1/3 of the error per frame is a proportional controller with gain
    // 0.33, which never converges to a moving target: it settles at a standing
    // error of (1/gain - 1) x target speed, so a strafing enemy at 400 px/s left
    // an 800 px trail the crosshair could never close. On a still target it took
    // eight frames to arrive, and eight frames of travel looks like the aim is
    // being dragged rather than yanked.
    const float smooth = cfg.smooth < 1.f ? 1.f : cfg.smooth;
    const float settle = cfg.settle_px < 0.f ? 0.f : cfg.settle_px;
    float mx = 0.f;
    float my = 0.f;

    // Already on the bone. This is not shaping, it is the difference between a
    // lock and a buzz:
    //
    // one count is about half a pixel at 90 fov on 1080p. With the whole error
    // going out, a 0.9 px error becomes 2 counts, lands at -0.1 px, and the next
    // frame sends 0 - so nothing oscillates. But a 0.7 px error becomes 1 count,
    // which lands at +0.2 the other way, and without a dead band the two states
    // alternate forever: the ~1-count pulse is the visible vibration on a still
    // target.
    if (settle > 0.f && aim_d <= settle) {
        r.hit = true;
        r.rest = true;
        r.fov_dist = aim_d;
        r.index = best->index;
        r.point = best_pt;
        return r;
    }

    if (cfg.realtime_ease) {
        const float nominal = cfg.tick_ms > 0 ? static_cast<float>(cfg.tick_ms) : 4.f;
        const float dt = in.dt_ms > 0.f ? in.dt_ms : nominal;
        const float tau = (smooth - 1.f) * nominal;
        const float gain = aimx::ease_gain(dt, tau);
        const Vec2 shaped = aimx::shape_step(dyaw / kx, dpitch / ky, gain, best_d,
                                             settle);
        mx = shaped.x;
        my = shaped.y;
    } else {
        mx = dyaw / kx / smooth;
        my = dpitch / ky / smooth;
    }

    // The last sub-count of the error. With smooth = 1 the whole error is asked
    // for, so the only thing left over is rounding: 0.4 of a count is not sent,
    // and the caller carries it, so a target that is 0.2 px away still gets a
    // count eventually instead of sitting there forever. That carry is what makes
    // the settle radius the only dead band - there is no second one hiding in the
    // rounding.
    if (smooth <= 1.f && !cfg.realtime_ease) {
        // A single count is the floor of what the mouse can express. Asking for
        // less than one while the error is larger than the settle radius means
        // the pulse never fires at all, which reads as "it stops just short".
        const float want_len = std::sqrt(mx * mx + my * my);
        const float err_len  = std::sqrt((dyaw / kx) * (dyaw / kx) + (dpitch / ky) * (dpitch / ky));
        if (want_len > 0.f && want_len < 1.f && err_len >= 1.f) {
            const float s = 1.f / want_len;
            mx *= s;
            my *= s;
        }
    }

    if (cfg.jitter > 0.f) {
        static int s = 0x2545F491;
        mx += (static_cast<float>(aimx::lcg(s) % 2001) - 1000.f) / 1000.f * cfg.jitter;
        my += (static_cast<float>(aimx::lcg(s) % 2001) - 1000.f) / 1000.f * cfg.jitter;
    }

    r.hit = true;
    r.fx = mx;
    r.fy = my;
    r.dx = static_cast<int>(std::lround(mx));
    r.dy = static_cast<int>(std::lround(my));
    r.fov_dist = aim_d;
    r.index = best->index;
    r.point = best_pt;
    return r;
}

inline bool aim_tick(const Game& g, const AimCfg& cfg, float w, float h, AimState& st) {
    const auto reset = [&] {
        st.rx = st.ry = 0.f;
        st.primed = false;
        st.accum_dx = st.accum_dy = 0;
        st.target_index = -1;
        st.last_index = -1;
        st.acquire_index = -1;
        st.tick_at = 0;
        st.sent_ok = false;
        st.sent_at = 0;
        st.lead = {};
        st.last_px = 0.f;      // a stale pixel error next to a -1 index reads as a lie
        st.ents_n = 0;
    };
    const auto release_trigger = [&] {
        if (st.trig_down) {
            aimx::click(false);
            st.trig_down = false;
            st.trig_at = aimx::now_ms();
        }
    };

    if (!cfg.enabled) {
        reset();
        release_trigger();
        st.aim_latched = false;
        st.trig_latched = false;
        return false;
    }

    // Aim and trigger are separate binds: the aim can be idle while the trigger
    // still wants a solve, so the solve runs if either one is active. Each bind
    // is hold or toggle on its own.
    const bool aim_held = bind_active(cfg.key, cfg.key_toggle, st.aim_latched, st.aim_was_down);
    const bool trig_held = cfg.triggerbot &&
        bind_active(cfg.trigger_key, cfg.trigger_toggle, st.trig_latched, st.trig_was_down);
    if (!aim_held && !trig_held) { reset(); release_trigger(); return false; }
    if (!aim_held) { st.rx = st.ry = 0.f; st.target_index = -1; }

    // Only aim while CS2 owns the foreground: otherwise the counts land in
    // whatever window the user alt-tabbed to.
    {
        DWORD fg_pid = 0;
        GetWindowThreadProcessId(GetForegroundWindow(), &fg_pid);
        if (fg_pid != g.pid()) { reset(); release_trigger(); return false; }
    }

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) { reset(); release_trigger(); return false; }

    AimInput in;
    // Raw angles only. The camera the engine renders with carries the recoil punch
    // subtracted out, smoothed over ~32 ms with a hard-jump bypass - which is
    // exactly right for drawing boxes (they stop climbing with the spray) and
    // exactly wrong for a solver. Feeding a filter to a controller makes the
    // controller chase the filter: during a spray the reference angle ramps
    // independently of the mouse, and every ramp step is a correction the solver
    // did not need. That is the flick.
    //
    // Aiming solves against the angle the mouse actually controls. Recoil
    // compensation, if it is wanted at all, is a rotation of the *target* and is
    // opt-in via cfg.rcs.
    in.cam = g.camera(pawn, 0.f);
    in.punch = cfg.rcs ? g.aim_punch(pawn) : Vec3{};
    in.lead = &st.lead;
    in.t_ms = static_cast<float>(aimx::now_ms());
    in.frame_ms = st.frame_ms;

    // Measure the real degrees-per-count from what the game did with the counts
    // we sent - signed, so direction is learned too. The counters accumulate
    // rather than comparing tick-to-tick: the game applies mouse input at its own
    // frame rate, so several of our 4 ms ticks can land in one of its frames. A
    // per-tick ratio would then see one big turn against one small count and
    // conclude the sensitivity is 4x what it is.
    // Calibration must watch the raw mouse angle, not the camera: the camera now
    // includes the recoil punch, which would look like a mouse turn mid-spray and
    // poison the measured scale.
    const Vec3 raw_angles = in.cam.raw_angles;   // same read the camera did
    if (st.primed) {
        const float obs_yaw   = normalize_deg(raw_angles.y - st.last_yaw);
        const float obs_pitch = normalize_deg(raw_angles.x - st.last_pitch);

        if ((std::fabs(obs_yaw) > 0.002f || std::fabs(obs_pitch) > 0.002f) &&
            (std::abs(st.accum_dx) >= 8 || std::abs(st.accum_dy) >= 8)) {
            const auto sample = [&](float observed, int sent) -> float {
                if (std::abs(sent) < 8) return 0.f;
                const float ratio = observed / static_cast<float>(sent);
                const float mag = std::fabs(ratio);
                if (mag < 0.001f || mag > 0.6f) return 0.f;
                return ratio;
            };
            const float sy = sample(obs_yaw, st.accum_dx);
            const float sp = sample(obs_pitch, st.accum_dy);

            // After the first couple of samples only accept values near the
            // running estimate - a hand drag during calibration otherwise drags
            // the scale with it.
            const auto gate = [&](float s, float current) -> float {
                if (s == 0.f) return 0.f;
                if (st.samples < 3 || current == 0.f) return s;
                const float k = s / current;
                return (k > 0.6f && k < 1.7f) ? s : 0.f;
            };
            const float gy0 = gate(sy, st.yaw_per_dx);
            const float gp0 = gate(sp, st.pitch_per_dy);

            // Sign and magnitude fences, both against the configured scale.
            //
            // The sample this removes is the one where the player was moving the
            // mouse while holding the bind: the observed turn is then mostly their
            // input, so the ratio carries their direction, not ours. A sample that
            // disagrees with the known sign of the axis, or lands outside a factor
            // of three of the configured sensitivity, is that sample.
            const float fb = cfg.sensitivity * cfg.yaw;
            const auto fits = [fb](float v, bool positive) {
                return aimx::scale_sample_ok(v, fb, positive);
            };
            const float gy = fits(gy0, /*yaw scale is negative*/ false) ? gy0 : 0.f;
            const float gp = fits(gp0, !cfg.invert_y) ? gp0 : 0.f;
            if (gy != 0.f) st.yaw_per_dx   = st.yaw_per_dx   != 0.f ? st.yaw_per_dx   * 0.8f + gy * 0.2f : gy;
            if (gp != 0.f) st.pitch_per_dy = st.pitch_per_dy != 0.f ? st.pitch_per_dy * 0.8f + gp * 0.2f : gp;
            if (gy != 0.f || gp != 0.f) ++st.samples;

            // Sanity fence: a scale outside anything a real sensitivity can
            // produce means a bad sample slipped through, and a bad scale makes
            // the solver emit nothing at all.
            if (std::fabs(st.yaw_per_dx) > 0.4f || (st.yaw_per_dx != 0.f && std::fabs(st.yaw_per_dx) < 0.0004f))
                st.yaw_per_dx = 0.f;
            if (std::fabs(st.pitch_per_dy) > 0.4f || (st.pitch_per_dy != 0.f && std::fabs(st.pitch_per_dy) < 0.0004f))
                st.pitch_per_dy = 0.f;

            st.accum_dx = 0;
            st.accum_dy = 0;
        }
    }
    st.last_pitch = raw_angles.x;
    st.last_yaw   = raw_angles.y;
    st.primed     = true;

    // Measure the game's frame interval from the angle stream. A tick where the
    // raw view did not change is a tick where the previous batch was still in
    // flight; a tick where it did change marks a frame boundary.
    {
        const std::uint64_t t = aimx::now_ms();
        if (st.prev_raw_ok) {
            const bool moved = std::fabs(raw_angles.y - st.prev_raw_yaw) > 1e-4f ||
                               std::fabs(raw_angles.x - st.prev_raw_pitch) > 1e-4f;
            if (moved) {
                const std::uint64_t gap = st.frame_at ? t - st.frame_at : 0;
                // Clamped: alt-tab, a menu, or a loading stutter must not drag the
                // estimate somewhere it never recovers from.
                if (gap >= 2 && gap <= 60) st.frame_ms = st.frame_ms * 0.85f + static_cast<float>(gap) * 0.15f;
                st.frame_at = t;
            }
        } else {
            st.frame_at = t;
        }
        st.prev_raw_yaw = raw_angles.y;
        st.prev_raw_pitch = raw_angles.x;
        st.prev_raw_ok = true;
    }

    // One send per game frame, always. The previous build skipped this gate for
    // anything further than 40 px from the bone, on the theory that far
    // corrections all point the same way. They do - but the loop runs at 250 Hz
    // and the engine consumes counts at 60-240 Hz, so skipping the gate meant
    // two or three corrections landing inside a single frame. Each of those was
    // solved from angles that did not yet include the ones already sent, so the
    // view overshot and came back. That is the shudder.
    //
    // Pacing against the measured frame interval keeps the flick quick without
    // stacking: one correction per frame is the fastest the engine can render
    // anyway, and anything above it is movement nobody sees, only overshoot.
    if (st.sent_ok) {
        const std::uint64_t since = aimx::now_ms() - st.sent_at;
        const float frame = st.frame_ms < 4.f ? 4.f : (st.frame_ms > 30.f ? 30.f : st.frame_ms);
        const std::uint64_t timeout = static_cast<std::uint64_t>(frame * 1.25f + 0.5f);

        if (aimx::send_too_soon(since, st.frame_ms)) return false;

        if (!aimx::input_consumed(raw_angles.y, raw_angles.x, st.sent_yaw, st.sent_pitch,
                                  since, 0.0008f, timeout)) {
            return false;
        }
        st.sent_ok = false;
    }

    // Steering is cheap; the process reads are not. A sparse snapshot is ~75 us
    // on this box, so at 250 Hz it costs about 2% of one core - cheap enough to
    // refresh every tick. Anything slower leaves the bone point stale for several
    // corrections, and a correction aimed at where the body *was* is a correction
    // the next tick has to undo: that oscillation is the jitter on a strafing
    // target.
    const std::uint64_t snap_now = aimx::now_ms();
    const bool fresh = snap_now - st.snap_at >= 4;
    if (fresh) st.snap_at = snap_now;

    // Sparse: the solver needs the pelvis..head spine, not feet, hands or the
    // whole 32-bone array. Same walk, roughly a quarter of the bytes.
    in.ents = g.snapshot(team, pawn, fresh, /*sparse=*/true);
    st.ents_n = static_cast<int>(in.ents.size());

    // Real tick length for the ease law, from the performance counter. NOT
    // GetTickCount64: that clock ticks at ~15.6 ms, so a 4 ms loop reads dt = 0
    // on most ticks and 16 on the next one, and a time-based gain built on those
    // numbers alternates between "almost nothing" and "the whole error". That is
    // a jerky aim that looks like the solver is broken.
    static LARGE_INTEGER qf{}, qc{}, last_qc{};
    if (!qf.QuadPart) QueryPerformanceFrequency(&qf);
    QueryPerformanceCounter(&qc);
    in.dt_ms = (last_qc.QuadPart && qf.QuadPart)
                   ? static_cast<float>((qc.QuadPart - last_qc.QuadPart) * 1000.0 /
                                        static_cast<double>(qf.QuadPart))
                   : 0.f;
    last_qc = qc;

    AimResult r = compute_move(in, cfg, w, h,
                               st.samples >= 3 ? st.yaw_per_dx   : 0.f,
                               st.samples >= 3 ? st.pitch_per_dy : 0.f,
                               st.target_index);
    st.last_px = r.fov_dist;
    st.last_dx = r.fx;
    st.last_dy = r.fy;
    st.last_index = r.index;

    // ---- demo-shape humaniser -------------------------------------------
    // A demo of an aimbot that teleports 180 degrees in one tick is not evidence
    // of anything subtle: it is evidence of exactly one program, forever. These
    // two knobs cost a few frames and remove that signature. Neither changes the
    // landing point, only the time taken to reach it.
    const std::uint64_t now = aimx::now_ms();

    // Notice, then correct: a fresh target starts a reaction clock and nothing
    // moves until it expires. Same target across ticks does not restart it.
    if (r.index != st.acquire_index) {
        st.acquire_index = r.index;
        st.acquire_at = now;
    }
    const bool settling = cfg.reaction_ms > 0.f && r.hit &&
        static_cast<float>(now - st.acquire_at) < cfg.reaction_ms;

    if (r.hit && cfg.max_turn_dps > 0.f) {
        const float dt = st.tick_at ? static_cast<float>(now - st.tick_at) / 1000.f
                                    : static_cast<float>(cfg.tick_ms) / 1000.f;
        const float step = cfg.max_turn_dps * (dt > 0.f ? dt : 0.004f);
        const float kx = st.yaw_per_dx   != 0.f ? st.yaw_per_dx   : -(cfg.sensitivity * cfg.yaw);
        const float ky = st.pitch_per_dy != 0.f ? st.pitch_per_dy :  (cfg.sensitivity * cfg.yaw);
        r.fx = aimx::cap_turn(r.fx, kx, step);
        r.fy = aimx::cap_turn(r.fy, ky, step);
        st.last_dx = r.fx;
        st.last_dy = r.fy;
    }
    st.tick_at = now;

    // Triggerbot: fire only when the crosshair is genuinely on the chosen bone,
    // on a fixed click/release cadence so it cannot hold the trigger down and
    // empty the magazine into a wall. `variance` randomises the wait per click,
    // because a machine-perfect 25.0 ms cadence is a signature of its own.
    if (trig_held) {
        const bool on_target = r.hit && !settling && r.fov_dist <= cfg.trigger_px;
        if (st.trig_down) {
            if (now - st.trig_at >= static_cast<std::uint64_t>(cfg.trigger_hold_ms)) {
                aimx::click(false);
                st.trig_down = false;
                st.trig_at = now;
            }
        } else if (on_target &&
                   now - st.trig_at >= static_cast<std::uint64_t>(cfg.trigger_delay_ms + st.trig_extra)) {
            aimx::click(true);
            st.trig_down = true;
            st.trig_at = now;
            if (cfg.trigger_variance_ms > 0) {
                static int s = 0x3F2A1B77;
                st.trig_extra = aimx::lcg(s) % (cfg.trigger_variance_ms + 1);
            }
        }
    } else {
        release_trigger();
    }

    if (!r.hit || !aim_held) { st.rx = st.ry = 0.f; st.target_index = -1; return false; }
    if (settling) { st.rx = st.ry = 0.f; return false; }   // still reacting
    st.target_index = r.index;

    // Inside the settle radius: hold, and drop the carried remainder. Keeping it
    // would let it accumulate over a dozen idle ticks and then fire a count that
    // the solver had already decided was not needed - the buzz comes back with
    // interest.
    if (r.rest) { st.rx = st.ry = 0.f; return false; }

    st.rx += r.fx;
    st.ry += r.fy;

    const int dx = static_cast<int>(std::lround(st.rx));
    const int dy = static_cast<int>(std::lround(st.ry));
    st.rx -= static_cast<float>(dx);
    st.ry -= static_cast<float>(dy);

    st.accum_dx += dx;
    st.accum_dy += dy;

    if (!dx && !dy) return false;

    aimx::move_mouse(dx, dy);

    // Remember where the view was when this batch left, so the next tick can ask
    // "has the game applied it yet" instead of assuming.
    st.sent_yaw = raw_angles.y;
    st.sent_pitch = raw_angles.x;
    st.sent_at = aimx::now_ms();
    st.sent_ok = true;
    return true;
}
