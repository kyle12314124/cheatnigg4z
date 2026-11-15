#pragma once
#include "esp.hpp"
#include "aim.hpp"
#include <windows.h>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

// Settings on disk.
//
// The panel is forty controls deep, and a build you have to re-tune every launch
// is a build you stop launching. `plate.cfg` is plain text next to the exe,
// written on exit and read on start: no registry, no ini parser, no signature
// beyond "a file someone typed the name of".
namespace cfgfile {

using Row = std::vector<std::string>;

inline std::unordered_map<std::string, Row> parse(const char* path) {
    std::unordered_map<std::string, Row> out;
    std::ifstream f(path);
    if (!f) return out;

    std::string line;
    while (std::getline(f, line)) {
        if (line.empty() || line[0] == '#') continue;
        std::istringstream ss(line);
        Row row;
        std::string tok;
        while (ss >> tok) row.push_back(tok);
        if (row.size() < 2) continue;
        const std::string key = row.front();
        row.erase(row.begin());
        out[key] = row;
    }
    return out;
}

inline void apply_bool(const std::unordered_map<std::string, Row>& m, const char* k, bool& v) {
    const auto it = m.find(k);
    if (it == m.end() || it->second.empty()) return;
    v = it->second[0] != "0";
}

inline void apply_int(const std::unordered_map<std::string, Row>& m, const char* k, int& v) {
    const auto it = m.find(k);
    if (it == m.end() || it->second.empty()) return;
    v = std::atoi(it->second[0].c_str());
}

inline void apply_float(const std::unordered_map<std::string, Row>& m, const char* k, float& v) {
    const auto it = m.find(k);
    if (it == m.end() || it->second.empty()) return;
    v = static_cast<float>(std::atof(it->second[0].c_str()));
}

inline void apply_rgba(const std::unordered_map<std::string, Row>& m, const char* k, float* v) {
    const auto it = m.find(k);
    if (it == m.end() || it->second.size() < 4) return;
    for (int i = 0; i < 4; ++i) v[i] = static_cast<float>(std::atof(it->second[static_cast<std::size_t>(i)].c_str()));
}

inline void load(const char* path, EspCfg& e, AimCfg& a) {
    const auto m = parse(path);
    if (m.empty()) return;   // first run: defaults stand

#define LB(field) apply_bool(m, "esp." #field, e.field);
    LB(box) LB(box_corner) LB(box_fill) LB(outline)
    LB(skeleton) LB(skel_joints) LB(skel_thick)
    LB(health) LB(hp_ramp) LB(hp_text)
    LB(distance) LB(head_dot) LB(snapline)
    LB(offscreen) LB(teammates)
#undef LB

#define LF(field) apply_float(m, "esp." #field, e.field);
    LF(max_dist_m) LF(recoil_cam) LF(fov_circle) LF(hidden_alpha) LF(skel_width) LF(smooth_ms)
    LF(ghost_ms)
#undef LF
    apply_int(m, "esp.vis_mode", e.vis_mode);
    // The two booleans an old file may carry are deliberately NOT honoured.
    //
    // `esp.visible_only 1` meant "hide pawns my observer bit does not mark", and
    // it is the single setting that can make the ESP look blind: on a map where
    // that bit never lights, every box vanishes and nothing says why. Anyone who
    // still has it in their file asked for it before "all pawns" existed, so the
    // default is applied instead of silently resurrecting the wall check. Set it
    // again in the panel if you actually want it - it is one radio button.
    apply_rgba(m, "esp.box_color", e.box_color);
    apply_rgba(m, "esp.skel_color", e.skel_color);
    apply_rgba(m, "esp.health_color", e.health_color);
    apply_rgba(m, "esp.target_color", e.target_color);
    apply_rgba(m, "esp.team_color", e.team_color);

#define AB(field) apply_bool(m, "aim." #field, a.field);
    AB(enabled) AB(rcs) AB(realtime_ease) AB(key_toggle) AB(visible_only) AB(triggerbot) AB(trigger_toggle)
    AB(invert_y)
#undef AB

#define AI(field) apply_int(m, "aim." #field, a.field);
    AI(key) AI(bone) AI(tick_ms) AI(trigger_key)
    AI(trigger_variance_ms) AI(trigger_delay_ms) AI(trigger_hold_ms)
#undef AI

#define AF(field) apply_float(m, "aim." #field, a.field);
    AF(fov_px) AF(smooth) AF(settle_px) AF(sensitivity) AF(yaw) AF(rcs_scale) AF(recoil_cam)
    AF(jitter) AF(max_dist_m) AF(reaction_ms) AF(max_turn_dps) AF(trigger_px) AF(lead)
#undef AF

    // The shipped acquisition radius used to be 160 px, which is a ~12 degree cone
    // on a 768p screen: you had to be almost on the head before the solver lifted a
    // finger, which reads as "the aimbot does nothing". Anyone still carrying that
    // value never moved the slider, so it is migrated once rather than left to make
    // the aim look broken.
    if (a.fov_px == 160.f) a.fov_px = 280.f;

    // `aim.smooth` used to ship as 3, meaning "a third of the error per frame".
    // That is a gain of 0.33, which never closes a moving target and took eight
    // frames to reach a still one. Nobody who left it alone wanted a trail that
    // long, so it is migrated once; 1 is the full error per frame, i.e. a lock.
    // Anyone who genuinely picked a softer pull will have a value other than 3.
    if (a.smooth == 3.f) a.smooth = 1.f;

    // `esp.max_dist_m` shipped as 300 and hid everyone past 300 m. Distance is not
    // a reason to be blind on an open map, so the default is now unlimited and a
    // saved 300 - the old default, untouched - is migrated to 0.
    if (e.max_dist_m == 300.f) e.max_dist_m = 0.f;

    // The two aim settings that can only ever *remove* targets, forced off.
    //
    // `aim.visible_only` gates the solver on your own observer bit. When that bit
    // is wrong - a slot derivation that drifts, a spectator frame, a build where
    // the mask moves - the aim finds nothing while the ESP draws everything,
    // which reads exactly as "the ESP works and the aimbot is dead". Nobody has
    // ever asked for a wall check on the aim, and a wall check is the only thing
    // it can be.
    //
    // `aim.max_dist_m` shipped as 200 and silently ignored anything past 200 m.
    // An aim list with two bodies in it is a bad aimbot for reasons that have
    // nothing to do with the solver.
    a.visible_only = false;
    if (a.max_dist_m == 200.f) a.max_dist_m = 0.f;
}

inline bool save(const char* path, const EspCfg& e, const AimCfg& a) {
    std::ofstream f(path);
    if (!f) return false;

    f << "# plate settings - plain text, rewritten on exit.\n"
         "# delete this file and the built-in defaults come back.\n\n";

#define SB(field) f << "esp." #field << ' ' << (e.field ? 1 : 0) << '\n'
    SB(box); SB(box_corner); SB(box_fill); SB(outline);
    SB(skeleton); SB(skel_joints); SB(skel_thick);
    SB(health); SB(hp_ramp); SB(hp_text);
    SB(distance); SB(head_dot); SB(snapline);
    SB(offscreen); SB(teammates);
    f << "esp.vis_mode " << e.vis_mode << '\n';
#undef SB

#define SF(field) f << "esp." #field << ' ' << e.field << '\n'
    SF(max_dist_m); SF(recoil_cam); SF(fov_circle); SF(hidden_alpha);
    SF(skel_width); SF(smooth_ms); SF(ghost_ms);
#undef SF

    const auto rgba = [&](const char* name, const float* c) {
        f << "esp." << name << ' ' << c[0] << ' ' << c[1] << ' ' << c[2] << ' ' << c[3] << '\n';
    };
    rgba("box_color", e.box_color);
    rgba("skel_color", e.skel_color);
    rgba("health_color", e.health_color);
    rgba("target_color", e.target_color);
    rgba("team_color", e.team_color);

    f << '\n';
#define AB2(field) f << "aim." #field << ' ' << (a.field ? 1 : 0) << '\n'
    AB2(enabled); AB2(rcs); AB2(realtime_ease); AB2(key_toggle); AB2(visible_only); AB2(triggerbot); AB2(trigger_toggle);
    AB2(invert_y);
#undef AB2

#define AI2(field) f << "aim." #field << ' ' << a.field << '\n'
    AI2(key); AI2(bone); AI2(tick_ms); AI2(trigger_key);
    AI2(trigger_variance_ms); AI2(trigger_delay_ms); AI2(trigger_hold_ms);
#undef AI2

#define AF2(field) f << "aim." #field << ' ' << a.field << '\n'
    AF2(fov_px); AF2(smooth); AF2(settle_px); AF2(sensitivity); AF2(yaw); AF2(rcs_scale); AF2(recoil_cam);
    AF2(jitter); AF2(max_dist_m); AF2(reaction_ms); AF2(max_turn_dps); AF2(trigger_px); AF2(lead);
#undef AF2

    return f.good();
}

} // namespace cfgfile
