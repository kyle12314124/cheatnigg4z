#include <windows.h>
#include <shellapi.h>
#include <thread>
#include <atomic>
#include <mutex>
#include <memory>
#include <cstdio>
#include <cstring>

#include "mem.hpp"
#include "offsets.hpp"
#include "game.hpp"
#include "esp.hpp"
#include "aim.hpp"
#include "cfgfile.hpp"
#include <timeapi.h>
#include "overlay.hpp"
#include "selftest.hpp"
#include "demo.hpp"
#include "probe.hpp"
#include "schema.hpp"
#include "resolve.hpp"
#include "findpawn.hpp"
#include "inspect.hpp"
#include "xrefs.hpp"
#include "scan2.hpp"
#include "watch.hpp"
#include "pawnprobe.hpp"
#include "sweep.hpp"
#include "huntlist.hpp"
#include "findplayer.hpp"
#include "findlife.hpp"
#include "finds.hpp"
#include "dump16.hpp"
#include "auto.hpp"
#include "verify.hpp"
#include "redump.hpp"
#include "layout.hpp"
#include "fields.hpp"
#include "bones.hpp"
#include "diag.hpp"

static Offsets g_off;
static EspCfg  g_esp;
static AimCfg  g_aim;
static AimState g_aim_state;
static std::atomic<bool> g_run{ true };

// Session trace, written by the render thread once a second.
static std::FILE* g_trace_f = nullptr;
static std::uint64_t g_trace_at = 0;
static const std::uint64_t g_t0 = GetTickCount64();

static std::mutex g_mu;
static std::shared_ptr<Game> g_game;
static Process g_proc;
static bool g_demo = false;
static std::atomic<bool> g_menu_open{ false };

// One sample a second: what the list offered, what was drawn, and why the rest
// was not. Written to plate_trace.txt and mirrored into the panel, because "it
// works on bots" is a claim about data and the data has to be visible.
struct DiagSnap {
    std::uint64_t at = 0;
    std::uintptr_t pawn = 0;
    int team = 0;
    int cand = 0, drawn = 0, en = 0, tm = 0, unk = 0;
    int pitch = 0, pitch_detected = 0;   // slot pitch; 0 detected = we cannot find ourselves
    int self_hp = 0;
    bool self_in_list = false;   // our own pawn appears in the entity list: we are in a round
    int dead = 0, dorm = 0, stale = 0, bones = 0, seen = 0;
    int aim_idx = -1, aim_ents = 0, aim_view = 0;
    bool aim_hold = false;
    float aim_px = 0.f;
    struct Item { int index; const char* why; };
    Item drops[18]{};
    int ndrop = 0;
    int total_drops = 0;
    bool valid = false;
};
static DiagSnap g_diag;

static void trace_idle(std::uint64_t now, const char* why) {
    g_diag.valid = false;
    g_diag.at = now;
    if (!g_trace_f || now - g_trace_at < 1000) return;
    g_trace_at = now;
    std::fprintf(g_trace_f, "t %7llu  %s\n",
                 static_cast<unsigned long long>(now - g_t0), why);
    std::fflush(g_trace_f);
}

static void diag_tick(const Game& g, int team, std::uintptr_t pawn, std::uint64_t now) {
    if (now - g_trace_at < 1000) return;
    g_trace_at = now;

    std::vector<Game::Drop> slips;
    const std::vector<Entity> ents =
        g.snapshot(team, pawn, /*force=*/true, /*sparse=*/false, &slips,
                   /*include_team=*/true);

    DiagSnap d;
    d.at = now;
    d.valid = true;
    d.pawn = pawn;
    d.team = team;
    d.self_hp = g.health_of(pawn);
    d.pitch = static_cast<int>(g.stride_in_use());
    d.pitch_detected = static_cast<int>(g.stride_detected());
    {
        const std::vector<Game::Candidate> cs = g.cand_snapshot();
        for (const Game::Candidate& c : cs) if (c.pawn == pawn) { d.self_in_list = true; break; }
    }
    d.cand = static_cast<int>(g.cand_snapshot().size());
    d.drawn = static_cast<int>(ents.size());
    for (const Entity& e : ents) {
        if (!e.team_known) ++d.unk;
        else if (e.friendly) ++d.tm;
        else ++d.en;
        if (e.dormant) ++d.dorm;
        if (e.origin_stale) ++d.stale;
        if (e.bone_ok[kHead]) ++d.bones;
        if (e.visible) ++d.seen;
    }

    struct Reason { const char* why; int n; };
    Reason rs[10]{};
    int rn = 0;
    d.total_drops = static_cast<int>(slips.size());
    for (const Game::Drop& s : slips) {
        if (std::strstr(s.why, "dead")) ++d.dead;
        int i = 0;
        for (; i < rn; ++i) if (std::strcmp(rs[i].why, s.why) == 0) { ++rs[i].n; break; }
        if (i == rn && rn < 10) { rs[rn].why = s.why; rs[rn].n = 1; ++rn; }
        if (d.ndrop < 18) d.drops[d.ndrop++] = { s.index, s.why };
    }

    d.aim_idx = g_aim_state.last_index;
    d.aim_px = g_aim_state.last_px;
    d.aim_ents = g_aim_state.ents_n;
    d.aim_hold = g_aim_state.aim_was_down;

    // What the solver *would* receive right now, whether or not the bind is held.
    // The aim only builds its list while the key is down, which is correct for
    // cost and useless for diagnosis: the panel used to say "0 bodies" any time
    // the bind was up, which reads as a broken aim list. This is the same
    // snapshot call the aim thread makes, minus the mouse movement.
    d.aim_view = static_cast<int>(
        g.snapshot(team, pawn, /*force=*/true, /*sparse=*/false, nullptr,
                   /*include_team=*/false).size());
    g_diag = d;

    if (!g_trace_f) return;

    char why[256]{};
    std::size_t o = 0;
    for (int i = 0; i < rn && o < sizeof why; ++i) {
        o += static_cast<std::size_t>(std::snprintf(why + o, sizeof why - o, "%s%s x%d",
                                                    i ? ", " : "", rs[i].why, rs[i].n));
    }

    char line[768];
    std::snprintf(line, sizeof line,
                  "t %7llu  pawn %llX team %d  pitch %X%s cand %d  drawn %d  en %d tm %d unk %d "
                  "dead %d dorm %d stale %d bones %d seen %d  aim idx %d px %.1f "
                  "frame %.1f  bind %d  aiments %d  aimview %d  drops [%s]",
                  static_cast<unsigned long long>(now - g_t0),
                  static_cast<unsigned long long>(pawn), team,
                  d.pitch, d.pitch_detected ? "" : "!",
                  d.cand, d.drawn, d.en, d.tm, d.unk, d.dead, d.dorm, d.stale,
                  d.bones, d.seen, d.aim_idx,
                  static_cast<double>(d.aim_px),
                  static_cast<double>(g_aim_state.frame_ms),
                  g_aim_state.aim_was_down ? 1 : 0, d.aim_ents, d.aim_view, why);

    std::fputs(line, g_trace_f);
    std::fputc('\n', g_trace_f);
    std::fflush(g_trace_f);
}

// WIN32 subsystem has no console; borrow the parent's when launched from a shell.
static bool attach_console() {
    const HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    if (out && out != INVALID_HANDLE_VALUE) return true;   // inherited shell handle, redirect works
    if (!AttachConsole(ATTACH_PARENT_PROCESS) && !AllocConsole()) return false;
    FILE* f = nullptr;
    freopen_s(&f, "CONOUT$", "w", stdout);
    freopen_s(&f, "CONOUT$", "w", stderr);
    return true;
}

// Overlay opens first, game attaches whenever it appears. Restart-safe.
static void ensure_session() {
    std::lock_guard<std::mutex> lk(g_mu);
    if (g_game && g_game->ok()) return;

    if (g_proc.ok() && g_proc.module(L"client.dll") == 0) g_proc.detach();
    if (!g_proc.ok() && !g_proc.attach(L"cs2.exe")) { g_game.reset(); return; }

    g_game = std::make_shared<Game>(g_proc, g_off);
}

static std::shared_ptr<Game> current_game() {
    std::lock_guard<std::mutex> lk(g_mu);
    return g_game;
}

// Two checkboxes on one row so the panel stays short without hiding options.
static void cb_pair(const char* l1, bool* v1, const char* l2, bool* v2) {
    const float half = ImGui::GetContentRegionAvail().x * 0.5f;
    ImGui::Checkbox(l1, v1);
    if (l2) { ImGui::SameLine(half); ImGui::Checkbox(l2, v2); }
}

static void group(const char* label) {
    ImGui::Spacing();
    ImGui::TextDisabled("%s", label);
    ImGui::Separator();
    ImGui::Spacing();
}

// Which bind the panel is currently listening for. 0 = not listening; otherwise
// it is a pointer to the int the next key or mouse button is written into.
enum BindTarget { kBindNone = 0, kBindAim = 1, kBindTrigger = 2 };
static int g_bind_capture = kBindNone;
static std::uint64_t g_bind_armed_at = 0;

// "aim key   [mouse4 v]  style row: shows the current bind, and turns into a
// capture prompt on click. Any virtual key or mouse button is accepted - the
// next thing you press becomes the bind, ESC cancels.
static bool bind_row(const char* label, int& vk, int target) {
    char name[32];
    key_label(vk, name, sizeof name);

    const bool listening = (g_bind_capture == target);
    ImGui::AlignTextToFramePadding();
    ImGui::TextUnformatted(label);
    ImGui::SameLine(ImGui::GetWindowContentRegionMax().x - 130.f);

    char shown[48];
    if (listening) std::snprintf(shown, sizeof shown, "press any key##%d", target);
    else           std::snprintf(shown, sizeof shown, "%s##%d", name, target);

    if (listening) ImGui::PushStyleColor(ImGuiCol_Button, ImVec4(0.20f, 0.55f, 0.40f, 1.f));
    const bool clicked = ImGui::Button(shown, ImVec2(130.f, 0.f));
    if (listening) ImGui::PopStyleColor();

    if (clicked) {
        g_bind_capture = listening ? kBindNone : target;
        g_bind_armed_at = GetTickCount64();
    }
    if (ImGui::IsItemHovered() && !listening)
        ImGui::SetTooltip("click, then press any key or mouse button");
    return clicked;
}

// Returns true when the user asked to close the panel with the x button.
static bool draw_panel(const Overlay& overlay, bool live, int targets, int with_bones,
                       int drawn, int visible_n, int observer_bit, int derived_bit,
                       int controller_idx, float fov_deg) {
    bool want_close = false;

    ImGui::SetNextWindowSize(ImVec2(360.f, 648.f), ImGuiCond_FirstUseEver);
    ImGui::SetNextWindowPos(ImVec2(24.f, 24.f), ImGuiCond_FirstUseEver);
    ImGui::PushItemWidth(-96.f);

    if (ImGui::Begin("plate", nullptr, ImGuiWindowFlags_NoCollapse | ImGuiWindowFlags_NoSavedSettings)) {
        // --- status line -----------------------------------------------------
        {
            const ImVec4 dot = live ? ImVec4(0.16f, 0.88f, 0.48f, 1.f)
                                    : ImVec4(1.00f, 0.66f, 0.22f, 1.f);
            ImGui::ColorButton("##state", dot, ImGuiColorEditFlags_NoTooltip |
                                                ImGuiColorEditFlags_NoBorder, ImVec2(9.f, 9.f));
            ImGui::SameLine();
            ImGui::Text("%s", live ? "cs2 attached" : "waiting for cs2");

            char right[64];
            std::snprintf(right, sizeof right, "%.0f fps  %.2f ms",
                          static_cast<double>(overlay.fps()),
                          static_cast<double>(overlay.frame_ms()));
            const float close_w = 24.f;
            const float rw = ImGui::CalcTextSize(right).x + close_w + 16.f;

            ImGui::SameLine(ImGui::GetWindowContentRegionMax().x - rw);
            ImGui::TextDisabled("%s", right);
            ImGui::SameLine();
            ImGui::PushStyleColor(ImGuiCol_Button, ImVec4(0.20f, 0.13f, 0.15f, 1.f));
            ImGui::PushStyleColor(ImGuiCol_ButtonHovered, ImVec4(0.55f, 0.16f, 0.20f, 1.f));
            ImGui::PushStyleColor(ImGuiCol_ButtonActive, ImVec4(0.70f, 0.20f, 0.26f, 1.f));
            if (ImGui::Button("x", ImVec2(close_w, 0.f))) want_close = true;
            ImGui::PopStyleColor(3);
            if (ImGui::IsItemHovered()) ImGui::SetTooltip("close menu - f1 brings it back");
        }

        // --- build stamp -----------------------------------------------------
        // First line of every support answer is "are you running the build I
        // just sent". Putting it where the panel opens means that question is
        // answered by looking, not by another round of guessing.
        ImGui::TextDisabled("build %s    filter %s    teammates %s", build_stamp(),
                            g_esp.vis_mode == 0 ? "all pawns"
                                                : g_esp.vis_mode == 1 ? "fade unseen" : "only seen",
                            g_esp.teammates ? "on" : "off");

        // --- tabs ------------------------------------------------------------
        if (ImGui::BeginTabBar("##tabs", ImGuiTabBarFlags_None)) {
            if (ImGui::BeginTabItem("esp")) {
                group("elements");
                cb_pair("box", &g_esp.box, "corner", &g_esp.box_corner);
                cb_pair("fill", &g_esp.box_fill, "outline", &g_esp.outline);
                cb_pair("skeleton", &g_esp.skeleton, "head dot", &g_esp.head_dot);
                cb_pair("health", &g_esp.health, "hp text", &g_esp.hp_text);
                cb_pair("distance", &g_esp.distance, "snapline", &g_esp.snapline);
                cb_pair("joints", &g_esp.skel_joints, "depth stroke", &g_esp.skel_thick);
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("joints: a dot on every bone.\n"
                                      "depth stroke: line width follows how big the body is.");
                cb_pair("hp ramp", &g_esp.hp_ramp, "edge arrows", &g_esp.offscreen);
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("hp ramp: green -> yellow -> red by health.\n"
                                      "edge arrows: a pointer at the screen border for\n"
                                      "targets behind you or off screen.");
                ImGui::SliderFloat("skeleton width", &g_esp.skel_width, 0.5f, 2.5f, "%.2f x");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("multiplier on the whole skeleton's stroke.");
                ImGui::SliderFloat("smooth", &g_esp.smooth_ms, 0.f, 200.f, "%.0f ms");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("max filter time, applied while the body is still.\n"
                                      "it drops to ~12% as speed rises, so a running\n"
                                      "player is never lagged: 60 ms at rest, ~7 ms on a sprint.\n"
                                      "0 = every frame exactly as read.");
                ImGui::SliderFloat("ghost", &g_esp.ghost_ms, 0.f, 10000.f, "%.0f ms");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("how long a body keeps a faint last-known box after\n"
                                      "the server stops sending it. a player outside your\n"
                                      "PVS is not in the entity list at all - this is the only\n"
                                      "thing that can be drawn for them. 0 = off.");
                {
                    const espx::EspSmooth& ss = espx::smooth_state();
                    if (ss.jitter_raw_px > 0.02f || ss.jitter_px > 0.02f) {
                        const double raw = static_cast<double>(ss.jitter_raw_px);
                        const double now = static_cast<double>(ss.jitter_px);
                        ImGui::TextDisabled("box motion %.2f px/frame raw, %.2f drawn", raw, now);
                    }
                }

                group("filter");
                int mode = g_esp.vis_mode;
                if (ImGui::RadioButton("all pawns", mode == 0)) g_esp.vis_mode = 0;
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("draw every pawn the entity list offers. no mask read,\n"
                                      "no observer bit, nothing about the draw depends on\n"
                                      "where you are looking.");
                ImGui::SameLine();
                if (ImGui::RadioButton("fade unseen", mode == 1)) g_esp.vis_mode = 1;
                ImGui::SameLine();
                if (ImGui::RadioButton("only seen", mode == 2)) g_esp.vis_mode = 2;
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("the old wall check: hide pawns your own observer bit\n"
                                      "does not mark. if the bit is wrong on a map, boxes\n"
                                      "vanish - which is why 'all pawns' is the default.");
                ImGui::Checkbox("teammates", &g_esp.teammates);
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("draw your own side too, in the team colour.\n"
                                      "the ESP shows the server, not one team.\n"
                                      "the aimbot never aims at them either way.");

                group("range and camera");
                ImGui::SliderFloat("max dist", &g_esp.max_dist_m, 0.f, 500.f, "%.0f m");
                if (ImGui::IsItemHovered()) ImGui::SetTooltip("0 = unlimited");
                ImGui::SliderFloat("recoil cam", &g_esp.recoil_cam, 0.f, 4.f, "%.2f");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("punch x weapon_recoil_scale (2.0 on this build).\n"
                                      "0 = raw eye angles, boxes climb with the spray.");
                ImGui::SliderFloat("aim fov", &g_esp.fov_circle, 0.f, 600.f, "%.0f px");
                if (ImGui::IsItemHovered()) ImGui::SetTooltip("0 hides the circle");
                ImGui::SliderFloat("fade", &g_esp.hidden_alpha, 0.05f, 1.f, "%.2f");
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("aim")) {
                // Live state first, because "it is not locking" is either "the
                // bind is not down", "there is no target in range" or "the
                // solver is not allowed to send". Those are three different
                // answers and this block names which one you have while the game
                // is running, without a second console.
                group("state");
                {
                    const bool held = bind_down(g_aim.key);
                    const bool fg = ([] {
                        DWORD pid = 0;
                        GetWindowThreadProcessId(GetForegroundWindow(), &pid);
                        auto g = current_game();
                        return g && pid == g->pid();
                    })();
                    ImGui::Text("bind %s   cs2 front %s   frame %.1f ms",
                                held ? "DOWN" : "up", fg ? "yes" : "no",
                                static_cast<double>(g_aim_state.frame_ms));
                    ImGui::Text("target %d   px %.1f   %s",
                                g_aim_state.last_index, static_cast<double>(g_aim_state.last_px),
                                g_aim_state.sent_ok ? "sent, waiting for the frame" : "ready");
                    ImGui::Text("sens %.5f deg/count   %s",
                                static_cast<double>(g_aim_state.yaw_per_dx != 0.f
                                                        ? g_aim_state.yaw_per_dx
                                                        : -(g_aim.sensitivity * g_aim.yaw)),
                                g_aim_state.samples ? "measured" : "fallback until first move");
                    if (ImGui::SmallButton("reset scale")) {
                        // A scale learned from a contaminated window is the one
                        // way the aim can end up pulling the wrong distance. One
                        // click throws it away and the fallback takes over again.
                        g_aim_state.samples = 0;
                        g_aim_state.yaw_per_dx = 0.f;
                        g_aim_state.pitch_per_dy = 0.f;
                    }
                }

                group("target");
                ImGui::Checkbox("aimbot enabled", &g_aim.enabled);

                bind_row("aim bind", g_aim.key, kBindAim);
                {
                    char cur[32];
                    key_label(g_aim.key, cur, sizeof cur);
                    int mode = g_aim.key_toggle ? 1 : 0;
                    if (ImGui::Combo("mode", &mode, "hold\0toggle\0"))
                        g_aim.key_toggle = (mode == 1);
                }

                static const char* kBones[] = { "head", "neck", "chest", "pelvis" };
                static const int kValues[] = { kHead, kNeck, kSpine3, kPelvis };
                int bone_idx = 0;
                for (int i = 0; i < 4; ++i) if (kValues[i] == g_aim.bone) bone_idx = i;
                if (ImGui::Combo("bone", &bone_idx, kBones, 4)) g_aim.bone = kValues[bone_idx];

                group("feel");
                ImGui::SliderFloat("fov", &g_aim.fov_px, 10.f, 900.f, "%.0f px");
                ImGui::SliderFloat("converge", &g_aim.smooth, 1.f, 20.f, "%.1f");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("frames to reach the target. 1 = the whole error\n"
                                      "every frame, which is a lock. 3 = a third per frame,\n"
                                      "which trails a strafing player and never closes.");
                ImGui::SliderFloat("lead", &g_aim.lead, 0.f, 2.f, "%.1f frames");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("aim where the body will be when the counts render,\n"
                                      "not where the snapshot saw it. 0 = no lead.");
                ImGui::Checkbox("realtime ease (beta)", &g_aim.realtime_ease);
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("swaps the divisor for a first-order lag in real\n"
                                      "time. lands the last pixel and stops buzzing on a\n"
                                      "still target - but it changes the feel. off by default.");
                ImGui::SliderFloat("settle", &g_aim.settle_px, 0.f, 6.f, "%.1f px");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("realtime ease only: inside this of the bone, send nothing.\n"
                                      "0 = always correct, never rest.");
                if (ImGui::IsItemHovered()) ImGui::SetTooltip("1 = instant snap, higher = slower pull");
                ImGui::SliderFloat("jitter", &g_aim.jitter, 0.f, 4.f, "%.2f");
                ImGui::SliderFloat("max dist", &g_aim.max_dist_m, 0.f, 400.f, "%.0f m");

                group("human (demo shape)");
                ImGui::SliderFloat("reaction", &g_aim.reaction_ms, 0.f, 400.f, "%.0f ms");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("0 = off. A human notices before it corrects;\n"
                                      "150-250 ms is the range that looks like a wrist.");
                ImGui::SliderFloat("max turn", &g_aim.max_turn_dps, 0.f, 2000.f, "%.0f deg/s");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("0 = off. Caps crosshair speed. A human flick peaks\n"
                                      "near 700 deg/s; 180 in one tick is a demo signature.");

                group("filters");
                cb_pair("wall check", &g_aim.visible_only, nullptr, nullptr);
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("off (default): aim locks through walls and smoke.\n"
                                      "on: only pawns you can actually see.");
                ImGui::Checkbox("rcs (double compensation - leave off)", &g_aim.rcs);
                ImGui::Checkbox("invert y", &g_aim.invert_y);
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("only if you play with an inverted vertical axis.\n"
                                      "the direction of travel is fixed, never learned.");
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("trigger")) {
                group("triggerbot");
                ImGui::Checkbox("enabled", &g_aim.triggerbot);
                bind_row("trigger bind", g_aim.trigger_key, kBindTrigger);
                {
                    int mode = g_aim.trigger_toggle ? 1 : 0;
                    if (ImGui::Combo("mode", &mode, "hold\0toggle\0"))
                        g_aim.trigger_toggle = (mode == 1);
                }
                ImGui::SliderFloat("on target", &g_aim.trigger_px, 1.f, 40.f, "%.0f px");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("how close the crosshair must be to the chosen bone");
                ImGui::SliderInt("delay", &g_aim.trigger_delay_ms, 0, 300, "%d ms");
                ImGui::SliderInt("jitter", &g_aim.trigger_variance_ms, 0, 200, "%d ms");
                if (ImGui::IsItemHovered())
                    ImGui::SetTooltip("random extra wait per click. A perfect fixed\n"
                                      "cadence is as readable as an instant snap.");
                ImGui::SliderInt("hold", &g_aim.trigger_hold_ms, 5, 200, "%d ms");

                group("truth");
                ImGui::TextWrapped("Triggerbot clicks the left button through SendInput "
                                   "on its own cadence - it needs the same key held, and "
                                   "only fires while CS2 has focus.");
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("why")) {
                const DiagSnap& d = g_diag;
                if (!d.valid) {
                    ImGui::TextWrapped("no sample yet - this fills once a second in a round. "
                                       "if it stays empty the local player never resolved.");
                } else {
                    group("list");
                    ImGui::Text("pawn %llX   team %d   self hp %d",
                                static_cast<unsigned long long>(d.pawn), d.team, d.self_hp);
                    ImGui::Text("cand %d    drawn %d", d.cand, d.drawn);
                    ImGui::TextDisabled("slot pitch 0x%X  %s", d.pitch,
                                        d.pitch_detected ? "detected by finding us"
                                                         : "from offsets.cfg, not confirmed");
                    if (d.cand == 0)
                        ImGui::TextColored(ImVec4(1.f, 0.55f, 0.25f, 1.f),
                                           "the list is empty while you are alive:\n"
                                           "run plate.exe --why and send the first 10 lines");
                    ImGui::Text("enemy %d   team %d   unknown %d", d.en, d.tm, d.unk);
                    ImGui::Text("dead %d   dormant %d   stale %d", d.dead, d.dorm, d.stale);
                    ImGui::Text("bones %d   seen %d", d.bones, d.seen);

                    group("aim");
                    ImGui::Text("bind %s    target idx %d    px %.1f",
                                d.aim_hold ? "DOWN" : "up", d.aim_idx,
                                static_cast<double>(d.aim_px));
                    ImGui::Text("solver got %d bodies", d.aim_ents);
                    ImGui::TextDisabled("aim list would hold %d now (%s)", d.aim_view,
                                        d.aim_hold ? "bind down" : "bind up");
                    if (d.aim_view == 0 && d.en > 0)
                        ImGui::TextColored(ImVec4(1.f, 0.55f, 0.25f, 1.f),
                                           "%d enemies are drawn but none are aimable:\n"
                                           "the filter between them is the bug, not the maths",
                                           d.en);
                    if (d.aim_hold && d.aim_ents == 0)
                        ImGui::TextDisabled("bind is down and the solver has nothing:\n"
                                            "teammates, unknown side and cached positions\n"
                                            "are not in that list");
                    else if (!d.aim_hold)
                        ImGui::TextDisabled("bind up - the solver only builds a list while\n"
                                            "the aim key is held or the triggerbot is on");

                    group("dropped");
                    ImGui::TextDisabled("%d candidate(s) had no box, and why", d.total_drops);
                    for (int i = 0; i < d.ndrop; ++i)
                        ImGui::Text("%4d  %s", d.drops[i].index, d.drops[i].why);
                    if (d.total_drops > d.ndrop)
                        ImGui::TextDisabled("... %d more", d.total_drops - d.ndrop);
                }
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("colors")) {
                group("palette");
                ImGui::ColorEdit4("box", g_esp.box_color, ImGuiColorEditFlags_NoInputs);
                ImGui::ColorEdit4("target", g_esp.target_color, ImGuiColorEditFlags_NoInputs);
                ImGui::ColorEdit4("skeleton", g_esp.skel_color, ImGuiColorEditFlags_NoInputs);
                ImGui::ColorEdit4("health", g_esp.health_color, ImGuiColorEditFlags_NoInputs);

                group("presets");
                if (ImGui::Button("mint", ImVec2(-1.f, 0.f))) {
                    const float c[4] = { 0.16f, 0.95f, 0.45f, 1.f };
                    std::memcpy(g_esp.box_color, c, sizeof c);
                }
                if (ImGui::Button("cyan", ImVec2(-1.f, 0.f))) {
                    const float c[4] = { 0.25f, 0.80f, 1.00f, 1.f };
                    std::memcpy(g_esp.box_color, c, sizeof c);
                }
                if (ImGui::Button("violet", ImVec2(-1.f, 0.f))) {
                    const float c[4] = { 0.66f, 0.45f, 1.00f, 1.f };
                    std::memcpy(g_esp.box_color, c, sizeof c);
                }
                ImGui::EndTabItem();
            }

            if (ImGui::BeginTabItem("info")) {
                group("aim solve");
                ImGui::Text("target %s   dist %.0f px",
                            g_aim_state.last_index >= 0 ? "locked" : "-",
                            static_cast<double>(g_aim_state.last_px));
                ImGui::Text("move %.1f, %.1f count", static_cast<double>(g_aim_state.last_dx),
                            static_cast<double>(g_aim_state.last_dy));
                ImGui::TextDisabled("scale %.4f yaw / %.4f pitch per count (%d samples)",
                                    static_cast<double>(g_aim_state.yaw_per_dx),
                                    static_cast<double>(g_aim_state.pitch_per_dy),
                                    g_aim_state.samples);

                group("this frame");
                ImGui::Text("%d target(s), %d with bones", targets, with_bones);
                ImGui::Text("%d box(es) drawn, %d visible", drawn, visible_n);
                ImGui::TextDisabled("observer bit %d (derived %d, controller idx %d)",
                                    observer_bit, derived_bit, controller_idx);
                ImGui::TextDisabled("fov %.0f deg - projection follows the scope", fov_deg);
                if (live && drawn == 0 && targets > 0)
                    ImGui::TextColored(ImVec4(1.f, 0.66f, 0.22f, 1.f),
                                       "none on screen - targets are behind you");
                if (live && targets > 0 && visible_n == 0)
                    ImGui::TextColored(ImVec4(1.f, 0.66f, 0.22f, 1.f),
                                       "none in my line of sight - --vis to check");

                group("keys");
                ImGui::BulletText("f1 / insert - menu");
                ImGui::BulletText("f2 / end - exit");
                ImGui::BulletText("mouse4/5 - aim (while enabled)");
                ImGui::BulletText("aim and trigger only work with cs2 focused");

                group("notes");
                ImGui::TextWrapped("recoil cam 2.0 matches weapon_recoil_scale. If boxes "
                                   "still climb while spraying, run --punch and send the rows.");
                ImGui::EndTabItem();
            }
            ImGui::EndTabBar();
        }

        ImGui::Spacing();
        ImGui::Separator();
        ImGui::TextDisabled("%s   |   %s", overlay.interactive() ? "menu ON - mouse free"
                                                               : "click-through - f1 for menu",
                            live ? "tracking" : "idle");
        ImGui::TextDisabled("f1 menu   esc close   f2 exit");
    }
    ImGui::End();
    ImGui::PopItemWidth();
    return want_close;
}

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR cmdline, int) {
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);

    // 1 ms timer resolution, per process since Win10 2004. Without it Sleep(4)
    // in the aim loop actually sleeps 15.6 ms, so the solver runs at ~64 Hz with
    // a random 0-16 ms wobble in every tick - which is felt as the aim stuttering
    // and as uneven corrections. Costs nothing on battery that a game does not
    // already cost.
    timeBeginPeriod(1);

    g_off = Offsets::load("offsets.cfg");
    cfgfile::load("plate.cfg", g_esp, g_aim);
    g_demo = cmdline && wcsstr(cmdline, L"--demo") != nullptr;

    if (cmdline && (wcsstr(cmdline, L"--selftest") || wcsstr(cmdline, L"-t"))) {
        attach_console();
        const int rc = run_selftest(g_off, "offsets.cfg");
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--demoaim")) {
        attach_console();
        const int rc = run_demoaim(g_aim);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--probe")) {
        attach_console();
        const int rc = run_probe(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--bench")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--bench") + 7;
        while (*v == L' ') ++v;
        const int secs = *v >= L'0' && *v <= L'9' ? _wtoi(v) : 5;
        const int rc = run_bench(g_off, secs);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--punch")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--punch") + 7;
        while (*v == L' ') ++v;
        const int secs = *v >= L'0' && *v <= L'9' ? _wtoi(v) : 12;
        const int rc = run_punch(g_off, secs);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--bitcheck")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--bitcheck") + 10;
        while (*v == L' ') ++v;
        const int secs = (*v >= L'0' && *v <= L'9') ? _wtoi(v) : 30;
        const int rc = run_bitcheck(g_off, secs);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--fovprobe")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--fovprobe") + 10;
        while (*v == L' ') ++v;
        const int secs = (*v >= L'0' && *v <= L'9') ? _wtoi(v) : 20;
        const int rc = run_fovprobe(g_off, secs);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--playerslot")) {
        attach_console();
        const int rc = run_playerslot(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--uibench")) {
        attach_console();
        const int rc = run_uibench(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--espshot")) {
        attach_console();
        char path[MAX_PATH] = "esp.raw";
        if (const wchar_t* q = wcsstr(cmdline, L"--espshot")) {
            q += 9;
            while (*q == L' ') ++q;
            if (*q) WideCharToMultiByte(CP_ACP, 0, q, -1, path, sizeof path - 1, nullptr, nullptr);
        }
        const int rc = run_espshot(g_off, path);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--slots")) {
        attach_console();
        const int rc = run_slots(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--vis")) {
        attach_console();
        const int rc = run_vis(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--list")) {
        attach_console();
        const int rc = run_list(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--live")) {
        attach_console();
        int secs = 15;
        if (const wchar_t* v = wcsstr(cmdline, L"--live")) {
            const wchar_t* p = v + 6;
            while (*p == L' ') ++p;
            if (*p >= L'0' && *p <= L'9') secs = _wtoi(p);
        }
        if (secs < 1) secs = 1;
        if (secs > 600) secs = 600;
        const int rc = run_live(g_off, g_esp, g_aim, secs);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--cfg")) {
        attach_console();
        const int rc = run_cfg(g_esp, g_aim);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--aimprobe")) {
        attach_console();
        const int rc = run_aimprobe(g_off, g_aim);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--why")) {
        attach_console();
        const int rc = run_why(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--chunks")) {
        attach_console();
        const int rc = run_chunks(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--diag")) {
        attach_console();
        const int rc = run_diag(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--verify")) {
        attach_console();
        const int rc = run_verify(g_off, "offsets.cfg");
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--redump")) {
        attach_console();
        const int rc = run_redump(g_off, "offsets.cfg");
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--bonemap")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--bonemap") + 10;
        while (*v == L' ') ++v;
        char addr[64] = {};
        WideCharToMultiByte(CP_ACP, 0, v, -1, addr, 63, nullptr, nullptr);
        const int rc = run_bonemap(g_off, addr);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--bones")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--bones") + 7;
        while (*v == L' ') ++v;
        char addr[64] = {};
        WideCharToMultiByte(CP_ACP, 0, v, -1, addr, 63, nullptr, nullptr);
        const int rc = run_bones(g_off, addr);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--fields")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--fields") + 8;
        while (*v == L' ') ++v;
        wchar_t win[256] = {};
        wcsncpy_s(win, v, _TRUNCATE);
        wchar_t* ctx = nullptr;
        const wchar_t* a = wcstok_s(win, L" ", &ctx);
        const wchar_t* b = wcstok_s(nullptr, L" ", &ctx);
        const wchar_t* c = wcstok_s(nullptr, L" ", &ctx);
        char addr[64] = {};
        if (a) WideCharToMultiByte(CP_ACP, 0, a, -1, addr, 63, nullptr, nullptr);
        const std::uint64_t lo = b ? static_cast<std::uint64_t>(_wcstoui64(b, nullptr, 16)) : 0x300ull;
        const std::uint64_t hi = c ? static_cast<std::uint64_t>(_wcstoui64(c, nullptr, 16)) : 0x400ull;
        const int rc = run_fields(addr, lo, hi);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--layout")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--layout") + 8;
        while (*v == L' ') ++v;
        std::uintptr_t lo = static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16));
        if (!lo) lo = g_off.dwEntityList;
        const int rc = run_layout(g_off, lo);
        std::fflush(stdout);
        return rc;
    }


    if (cmdline && wcsstr(cmdline, L"--entdump")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--entdump") + 9;
        while (*v == L' ') ++v;
        const std::uintptr_t listOff = static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16));
        const int rc = run_entdump(g_off, listOff);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--calibrate")) {
        attach_console();
        Process cp;
        if (!cp.attach(L"cs2.exe")) { std::printf("calibrate: cs2.exe not running\n"); std::fflush(stdout); return 1; }
        const bool ok = autocalibrate(cp, g_off, true);
        std::printf("calibrate: %s\n", ok ? "resolved" : "failed");
        std::fflush(stdout);
        return ok ? 0 : 2;
    }

    if (cmdline && wcsstr(cmdline, L"--names")) {
        attach_console();
        const int rc = run_names(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--dump16")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--dump16") + 8;
        while (*v == L' ') ++v;
        const std::uintptr_t lo = static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16));
        const wchar_t* comma = wcschr(v, L',');
        const int cs = comma ? static_cast<int>(_wcstoui64(comma + 1, nullptr, 10)) : 16;
        const wchar_t* comma2 = comma ? wcschr(comma + 1, L',') : nullptr;
        const int lim = comma2 ? static_cast<int>(_wcstoui64(comma2 + 1, nullptr, 10)) : 60;
        const int rc = run_dump16(g_off, lo, cs, lim);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--finds")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--finds") + 7;
        while (*v == L' ') ++v;
        char want[64] = "player";
        if (*v) WideCharToMultiByte(CP_UTF8, 0, v, -1, want, 63, nullptr, nullptr);
        for (int i = static_cast<int>(std::strlen(want)) - 1; i >= 0; --i) {
            if (want[i] == ' ' || want[i] == '\t') want[i] = 0; else break;
        }
        const int rc = run_finds(g_off, want);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--findlife")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--findlife") + 10;
        while (*v == L' ') ++v;
        int hp = 100, team = 2;
        if (*v) { hp = static_cast<int>(_wcstoui64(v, nullptr, 10)); }
        const wchar_t* w = wcschr(v, L',');
        if (w) team = static_cast<int>(_wcstoui64(w + 1, nullptr, 10));
        const int rc = run_findlife(g_off, hp, team);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--findplayer")) {
        attach_console();
        const int rc = run_findplayer(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--huntdata")) {
        attach_console();
        const int rc = run_huntlist(g_off, true);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--hunt")) {
        attach_console();
        const int rc = run_huntlist(g_off, false);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--sweep")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--sweep") + 7;
        while (*v == L' ') ++v;
        std::uintptr_t lo = static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16));
        if (!lo) lo = g_off.dwEntityList;
        const int rc = run_sweep(g_off, lo);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--pawnprobe")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--pawnprobe") + 11;
        while (*v == L' ') ++v;
        std::uintptr_t lo = static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16));
        if (!lo) lo = g_off.dwEntityList;
        const int rc = run_pawnprobe(g_off, lo);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--watch")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--watch") + 7;
        while (*v == L' ') ++v;
        std::uintptr_t lo = static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16));
        if (!lo) lo = g_off.dwEntityList;
        int seconds = 900;
        if (const wchar_t* comma = wcschr(v, L',')) seconds = static_cast<int>(_wcstoui64(comma + 1, nullptr, 10));
        const int rc = run_watch(g_off, lo, seconds);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--scan2")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--scan2") + 7;
        while (*v == L' ') ++v;
        const int rc = run_scan2(g_off, static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16)));
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--xrefs")) {
        attach_console();
        const int rc = run_xrefs(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--ents")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--ents") + 6;
        while (*v == L' ') ++v;
        const int rc = run_ents(g_off, static_cast<std::uintptr_t>(_wcstoui64(v, nullptr, 16)));
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--inspect")) {
        attach_console();
        const wchar_t* v = wcsstr(cmdline, L"--inspect") + 9;
        while (*v == L' ') ++v;
        const int rc = run_inspect(g_off, _wcstoui64(v, nullptr, 16));
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--findpawn")) {
        attach_console();
        const int rc = run_findpawn(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--resolve")) {
        attach_console();
        const int rc = run_resolve(g_off);
        std::fflush(stdout);
        return rc;
    }

    if (cmdline && wcsstr(cmdline, L"--schema")) {
        attach_console();
        std::string path;
        if (const wchar_t* q = wcsstr(cmdline, L"--dll")) {
            int argc = 0;
            LPWSTR* argv = CommandLineToArgvW(GetCommandLineW(), &argc);
            for (int i = 0; argv && i + 1 < argc; ++i) {
                if (_wcsicmp(argv[i], L"--dll") == 0) {
                    char buf[MAX_PATH * 2]{};
                    WideCharToMultiByte(CP_ACP, 0, argv[i + 1], -1, buf, sizeof buf - 1, nullptr, nullptr);
                    path = buf;
                }
            }
            if (argv) LocalFree(argv);
            (void)q;
        }
        const int rc = run_schema(path.empty() ? nullptr : path.c_str());
        std::fflush(stdout);
        return rc;
    }

    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);

    // Evidence, on disk, from every session. Every "it only breaks in a real
    // match" so far has needed the same four numbers - candidates, drawn, why the
    // rest were not, and the aim state - and asking for them mid-round is not a
    // plan. One line a second to plate_trace.txt costs nothing.
    if (!(cmdline && wcsstr(cmdline, L"--notrace"))) {
        if (fopen_s(&g_trace_f, "plate_trace.txt", "w") != 0) g_trace_f = nullptr;
        if (g_trace_f) {
            std::fprintf(g_trace_f, "plate trace  build %s\n", build_stamp());
            std::fflush(g_trace_f);
        }
    }

    Overlay overlay;
    if (!overlay.create(sw, sh, L"")) {
        attach_console();
        std::printf("overlay create failed\n");
        std::fflush(stdout);
        return 1;
    }

    ensure_session();

    std::thread aim_thread([&] {
        // Above normal: the aim thread shares the box with the render thread and
        // the game itself. At default priority a scheduling hiccup delays a tick,
        // and a delayed tick is a late correction - the aim feels like it hitches
        // even though the solver is fine.
        SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);

        int ticks = 0;
        std::uint64_t last_scan = 0;
        std::uint64_t deadline = aimx::now_ms();
        while (g_run.load()) {
            if (++ticks % 1000 == 0) ensure_session();
            if (auto g = current_game()) {
                if (g->ok()) {
                    // The entity walk lives here, not on the render thread. It is
                    // a few thousand reads and doing it inline is exactly what
                    // made the ESP hitch and lose bodies for a beat.
                    //
                    // A full sweep every 400 ms, in eight-chunk steps. It used to
                    // rotate 256 indices per call with a 1024 ceiling, so a
                    // player who joined after the cheat started could sit in a
                    // slot the scan never looked at - invisible all match. Chunks
                    // are one bulk read each, so the whole list fits in eight
                    // cheap steps instead of one 1.7 ms stall, and chunks past the
                    const std::uint64_t now = GetTickCount64();
                    // end of the table are rejected by pointer range, not read.
                    if (now - last_scan > 100) {
                        last_scan = now;
                        g->scan_step(8);
                    }
                    if (!g_menu_open.load()) {
                        aim_tick(*g, g_aim,
                                 static_cast<float>(GetSystemMetrics(SM_CXSCREEN)),
                                 static_cast<float>(GetSystemMetrics(SM_CYSCREEN)),
                                 g_aim_state);
                    }
                }
            }
            // Deadline pacing, not "work then sleep". Sleeping a fixed amount on
            // top of variable work gives a tick period that drifts with whatever
            // the process reads cost that round, and an aim loop whose period
            // wanders is an aim that stutters. The deadline absorbs the work
            // instead: the period stays at tick_ms and overruns are not carried
            // forward as accumulated debt.
            const std::uint64_t tick = static_cast<std::uint64_t>(g_aim.tick_ms < 1 ? 1 : g_aim.tick_ms);
            deadline += tick;
            const std::uint64_t t = aimx::now_ms();
            if (deadline <= t) deadline = t + 1;      // overran: start again from now
            const std::uint64_t wait = deadline - t;
            if (wait > 1) Sleep(static_cast<DWORD>(wait - 1));
        }
    });

    overlay.run([&](ImDrawList* dl, float w, float h) {
        const std::shared_ptr<Game> game = current_game();
        const bool live = game && game->ok();
        g_menu_open = overlay.interactive();

        int targets = 0;
        int with_bones = 0;
        int visible_n = 0;
        int drawn = 0;
        int observer_bit = -1;
        int derived_bit = -1;
        int controller_idx = 0;
        float fov_deg = 90.f;

        if (live) {
            std::uintptr_t pawn = 0;
            int team = 0;
            bool have = game->local_player(pawn, team);

            // Carry the last resolution for a moment instead of going dark. The
            // pawn pointer is stable across a respawn and the team never changes
            // mid-match, so a single failed read (round transition, death,
            // spectator switch) does not have to cost a frame of the whole
            // overlay - which is what "the ESP stopped detecting players" looks
            // like from inside the game.
            static std::uintptr_t last_pawn = 0;
            static int last_team = 0;
            static std::uint64_t last_ok = 0;
            const std::uint64_t now_ms = GetTickCount64();

            if (have && pawn) {
                last_pawn = pawn;
                last_team = team;
                last_ok = now_ms;
            } else if (last_pawn && now_ms - last_ok < 2000) {
                pawn = last_pawn;
                team = last_team;
                have = true;
            }

            if (have) {
                // Rebuild the whole list here only if nobody else has recently.
                // The aim thread sweeps every 400 ms; doing a full 1.2 ms sweep on
                // the render thread every 250 ms was a dropped frame four times a
                // second, which is felt as the game hitching - so this is the
                // safety net, not the schedule.
                if (game->scan_stale(600)) game->scan_world();

                const std::vector<Entity> ents =
                    game->snapshot(team, pawn, /*force=*/false, /*sparse=*/false,
                                   /*drops=*/nullptr, /*include_team=*/g_esp.teammates);
                targets = static_cast<int>(ents.size());
                for (const Entity& e : ents) {
                    if (e.bone_ok[kHead]) ++with_bones;
                    if (e.visible) ++visible_n;
                }
                observer_bit = game->player_slot();
                derived_bit = game->derived_slot();
                controller_idx = game->viewer_slot();
                diag_tick(*game, team, pawn, now_ms);

                Cam cam = game->camera(pawn, g_esp.recoil_cam);
                fov_deg = cam.fov;
                cam.use_matrix = false;   // eye-angle projection; see matrix_validates
                drawn = draw_esp(dl, ents, cam, g_esp, w, h, g_aim_state.target_index);
            } else {
                trace_idle(now_ms, "live, but the local player did not resolve");
            }
        } else if (g_demo) {
            std::vector<Entity> ents;
            Mat4 vm{};
            Vec3 eye{};
            make_demo_scene(ents, vm, eye, w / h);
            Cam cam;
            cam.eye = eye;
            cam.vm = vm;
            cam.use_matrix = true;
            drawn = draw_esp(dl, ents, cam, g_esp, w, h, -1);
        } else {
            trace_idle(GetTickCount64(), "no game process attached");
        }

        // A capture only makes sense while the panel is up: closing it must not
        // leave the overlay waiting to eat the next key pressed in game.
        if (!overlay.interactive()) g_bind_capture = kBindNone;

        // Bind capture lives on the render thread: the panel only asks which
        // binding is armed, the next key or button pressed fills it in. ESC
        // abandons the capture instead of assigning escape.
        if (g_bind_capture != kBindNone) {
            const int vk = (GetAsyncKeyState(VK_ESCAPE) & 0x8000) ? VK_ESCAPE
                                                                  : poll_any_key(g_bind_armed_at);
            if (vk == VK_ESCAPE) {
                g_bind_capture = kBindNone;
            } else if (vk) {
                if (g_bind_capture == kBindAim) g_aim.key = vk;
                else if (g_bind_capture == kBindTrigger) g_aim.trigger_key = vk;
                g_bind_capture = kBindNone;
            }
        }

        // The panel only exists while the menu is open. Closed means gone: no
        // window, no ImGui work, just the ESP - which is also the cheapest frame
        // this overlay can draw.
        if (overlay.interactive()) {
            if (draw_panel(overlay, live, targets, with_bones, drawn, visible_n,
                           observer_bit, derived_bit, controller_idx, fov_deg))
                overlay.set_interactive(false);
        }

        // Nothing painted and no menu: let the overlay drop to a probe rate.
        overlay.set_idle(drawn == 0 && !g_demo && !overlay.interactive());
    });

    g_run = false;
    if (aim_thread.joinable()) aim_thread.join();
    cfgfile::save("plate.cfg", g_esp, g_aim);
    timeEndPeriod(1);
    return 0;
}
