#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "game.hpp"
#include "math.hpp"
#include "esp.hpp"
#include "demo.hpp"
#include <windows.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <vector>

// Full ESP pipeline with no overlay: same local player, same snapshot, same
// projection the panel uses, printed as numbers. Answers "is it the maths or is
// it the window?" in one run.
inline int run_diag(const Offsets& off) {
    Process proc;
    if (!proc.attach(L"cs2.exe")) { std::printf("diag: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = proc.module(L"client.dll");
    if (!client) { std::printf("diag: no client.dll\n"); return 1; }

    Game g(proc, off);
    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);
    std::printf("diag: screen %dx%d  client.dll 0x%llX\n\n", sw, sh,
                static_cast<unsigned long long>(client));

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) {
        std::printf("diag: no local player (dead / menu / spectating)\n");
        return 2;
    }

    Cam cam;
    cam.eye = g.eye_position(pawn);
    cam.angles = g.eye_angles(pawn);
    cam.use_matrix = false;   // eye-angle projection carries the ESP

    {
        const Mat4 vm = g.view_matrix();
        const bool ok = matrix_validates(vm, cam.eye, cam.angles,
                                         static_cast<float>(sw), static_cast<float>(sh));
        std::printf("local pawn 0x%llX team %d\n", static_cast<unsigned long long>(pawn), team);
        std::printf("eye   %.1f %.1f %.1f\n", cam.eye.x, cam.eye.y, cam.eye.z);
        std::printf("angle %.1f %.1f\n", cam.angles.x, cam.angles.y);
        const Vec3 punch = g.aim_punch(pawn);
        std::printf("punch %.2f %.2f   (camera = angle - punch, so boxes stop riding the spray)\n",
                    static_cast<double>(punch.x), static_cast<double>(punch.y));
        std::printf("view matrix: %s\n\n",
                    ok ? "validates - available, not required" : "unusable - projecting from angles");
    }

    // straight ahead must land dead centre
    {
        const float pr = cam.angles.x * kDeg2Rad;
        const float yr = cam.angles.y * kDeg2Rad;
        const Vec3 fwd{ std::cos(pr) * std::cos(yr), std::cos(pr) * std::sin(yr), -std::sin(pr) };
        Vec2 c{};
        const bool ok = cam.project(cam.eye + fwd * 500.f, c, static_cast<float>(sw), static_cast<float>(sh));
        std::printf("forward 500u -> %s %.1f,%.1f (expect %d,%d)\n\n",
                    ok ? "" : "OFFSCREEN", static_cast<double>(c.x), static_cast<double>(c.y),
                    sw / 2, sh / 2);
    }

    g.scan_all();
    const std::vector<Entity> ents = g.snapshot(team, pawn);
    std::printf("  idx  hp  dist   head(x,y)      feet(x,y)     onscreen  bones\n");
    int on_screen = 0;
    std::vector<std::pair<int, int>> heads;
    for (const Entity& e : ents) {
        const Vec3 head_pos = e.bone_ok[kHead] ? e.bones[kHead] : (e.origin + Vec3{ 0.f, 0.f, 72.f });
        Vec3 feet_pos = e.origin;
        if (e.bone_ok[kLFoot] && e.bone_ok[kRFoot]) feet_pos = (e.bones[kLFoot] + e.bones[kRFoot]) * 0.5f;

        Vec2 h{}, f{};
        const bool hok = cam.project(head_pos, h, static_cast<float>(sw), static_cast<float>(sh));
        const bool fok = cam.project(feet_pos, f, static_cast<float>(sw), static_cast<float>(sh));
        const bool vis = hok && fok && h.x > 0.f && h.x < sw && h.y > 0.f && h.y < sh;
        if (vis) ++on_screen;
        if (hok) {
            const std::pair<int, int> key{ static_cast<int>(h.x), static_cast<int>(h.y) };
            bool seen = false;
            for (const auto& k : heads) if (k == key) { seen = true; break; }
            if (!seen) heads.push_back(key);
        }

        int bones = 0;
        for (int b = 0; b < kBoneCount; ++b) if (e.bone_ok[b]) ++bones;

        std::printf("  %4d %3d %5.0fm  %6.0f,%-6.0f %6.0f,%-6.0f   %-3s     %d\n",
                    e.index, e.health, static_cast<double>(units_to_metres(dist_units(cam.eye, e.origin))),
                    static_cast<double>(h.x), static_cast<double>(h.y),
                    static_cast<double>(f.x), static_cast<double>(f.y),
                    vis ? "yes" : "no", bones);
    }
    const int distinct = static_cast<int>(heads.size());
    std::printf("\n  %zu target(s), %d on screen, %d distinct head position(s)\n",
                ents.size(), on_screen, distinct);
    if (ents.size() > 1 && distinct <= 1) {
        std::printf("  -> every head lands on one pixel: the projection is degenerate,\n"
                    "     not the entities. That is the all-zero view matrix trap.\n");
    }

    // aim solve against the closest-to-crosshair head
    {
        AimCfg cfg;
        AimInput in;
        in.cam = cam;
        in.punch = g.aim_punch(pawn);
        in.ents = ents;
        const AimResult r = compute_move(in, cfg, static_cast<float>(sw), static_cast<float>(sh));
        std::printf("aim: %s  dx %d dy %d  fovdist %.1f  (fov cap %.0f, smooth %.1f, sens %.2f)\n",
                    r.hit ? "target" : "no target in fov", r.dx, r.dy,
                    static_cast<double>(r.fov_dist), static_cast<double>(cfg.fov_px),
                    static_cast<double>(cfg.smooth), static_cast<double>(cfg.sensitivity));
        if (r.hit && r.dx == 0 && r.dy == 0) {
            std::printf("     zero counts: correction is under one mouse count per tick\n");
            std::printf("     -> raise smooth? no: lower it, or lower sens in the panel\n");
        }
        if (!r.hit && !ents.empty()) {
            std::printf("     targets exist but none inside %.0f px of centre - crosshair not near one\n",
                        static_cast<double>(cfg.fov_px));
        }
    }
    return 0;
}

// How much each per-tick call actually costs, in microseconds, against the live
// process. The overlay and the aim thread both pay these numbers at 60 Hz and
// 250 Hz; anything in the hundreds is felt as stutter.
//   plate.exe --bench [seconds]
inline int run_bench(const Offsets& off, int seconds) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("bench: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("bench: no client.dll\n"); return 1; }

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) { std::printf("bench: no local player\n"); return 2; }

    g.scan_all();

    const auto time_it = [](const char* name, int iters, const std::function<void()>& fn) {
        const std::uint64_t t0 = GetTickCount64();
        LARGE_INTEGER f{}, a{}, b{};
        QueryPerformanceFrequency(&f);
        QueryPerformanceCounter(&a);
        for (int i = 0; i < iters; ++i) fn();
        QueryPerformanceCounter(&b);
        const double us = (static_cast<double>(b.QuadPart - a.QuadPart) * 1e6 /
                           static_cast<double>(f.QuadPart)) / iters;
        std::printf("  %-22s %8.1f us/call   x%d\n", name, us, iters);
        (void)t0;
    };

    std::printf("bench %d s vs live process\n\n", seconds);
    time_it("local_player", 400, [&] { std::uintptr_t q = 0; int t = 0; g.local_player(q, t); });
    time_it("camera", 400, [&] { g.camera(pawn, 2.f); });
    time_it("snapshot (cached)", 4000, [&] { g.snapshot(team, pawn); });
    time_it("scan_chunk (57 KB bulk)", 100, [&] { g.scan_slice(); });
    time_it("scan_world (16 chunks)", 20, [&] { g.scan_world(); });
    time_it("bone resolve cache", 2000, [&] { g.resolve_bones(pawn); });

    // Uncached: what one full snapshot really costs when it has to go to the
    // process for everything. `force` is the only honest way to measure it - the
    // cache is not keyed on the team, so a repeat call would just hit it.
    time_it("snapshot (cold)", 50, [&] { g.snapshot(team, pawn, /*force=*/true); });

    // The aim thread's version: same walk, pelvis..head only. This is the number
    // that decides what 250 solver ticks a second actually cost.
    time_it("snapshot (cold, sparse)", 50, [&] { g.snapshot(team, pawn, true, true); });
    return 0;
}

// Live recoil sampling: prints shots fired, the punch vector we read, the raw eye
// angles and the camera built from them, ten times a second. Hold the trigger
// while it runs and the row that moves is the field the camera is following.
//   plate.exe --punch [seconds]
inline int run_punch(const Offsets& off, int seconds) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("punch: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("punch: no client.dll\n"); return 1; }

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) { std::printf("punch: no local player - join a round\n"); return 2; }

    const std::uintptr_t svc = p.read<std::uintptr_t>(pawn + off.m_pAimPunchServices);
    std::printf("pawn 0x%llX  punch services 0x%llX  (%.0f s - spray a full mag at a wall)\n\n",
                static_cast<unsigned long long>(pawn),
                static_cast<unsigned long long>(svc), static_cast<double>(seconds));
    std::printf("  time  shots  step.x  step.y   punch.x  punch.y   eye.x    eye.y  | svc+0x30..0x5C\n");

    Vec3 prev{};
    bool prev_ok = false;
    const std::uint64_t end = GetTickCount64() + static_cast<std::uint64_t>(seconds) * 1000;
    while (GetTickCount64() < end) {
        const int shots = g.shots_fired(pawn);
        const Vec3 punch = g.aim_punch(pawn);
        const Vec3 eye = g.eye_angles(pawn);

        const float dx = prev_ok ? punch.x - prev.x : 0.f;
        const float dy = prev_ok ? punch.y - prev.y : 0.f;
        prev = punch;
        prev_ok = true;

        // step is the answer to "does this field jump": a punch *angle* ramps as
        // the spray climbs and decays once you stop. A punch *velocity* flips
        // sign every sample, and correcting with it shakes the ESP.
        std::printf("  %5llu  %5d  %6.2f  %6.2f  %8.3f %8.3f  %7.2f %7.2f   |",
                    static_cast<unsigned long long>(GetTickCount64() / 100),
                    shots, static_cast<double>(dx), static_cast<double>(dy),
                    static_cast<double>(punch.x), static_cast<double>(punch.y),
                    static_cast<double>(eye.x), static_cast<double>(eye.y));
        if (svc) {
            for (int o = 0x30; o <= 0x5C; o += 4)
                std::printf(" %6.2f", static_cast<double>(p.read<float>(svc + o)));
        }
        std::printf("\n");
        std::fflush(stdout);
        Sleep(100);
    }
    return 0;
}

// Walk the low entity indices where player *controllers* live and print enough
// per entry to identify the local one: pointer equality with the controller the
// static points at, m_bIsLocalPlayerController, split-screen slot, and the pawn
// handle. The mask bit we need is the local controller's player slot, and this
// prints the index the engine actually uses for it on this build.
//   plate.exe --playerslot
inline int run_playerslot(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("playerslot: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("playerslot: no client.dll\n"); return 1; }

    const std::uintptr_t ctrl = g.local_controller();
    std::uintptr_t pawn = 0;
    int team = 0;
    g.local_player(pawn, team);
    std::printf("local controller 0x%llX   local pawn 0x%llX  team %d\n",
                static_cast<unsigned long long>(ctrl),
                static_cast<unsigned long long>(pawn), team);
    std::printf("controller vtable 0x%llX\n\n",
                static_cast<unsigned long long>(ctrl ? p.read<std::uintptr_t>(ctrl) : 0));

    const std::uintptr_t ctrl_vt = ctrl ? p.read<std::uintptr_t>(ctrl) : 0;
    const int slot = g.player_slot();
    std::printf("derived observer bit: %d  (controller index %d, bit = (index & 0x%llX) - 1)\n\n",
                slot, g.viewer_slot(),
                static_cast<unsigned long long>(off.entChunkMask));

    // Every controller in the list, by vtable, with the bit this rule gives it.
    // If the observed mask bits line up with this column the rule is right; if
    // they line up with something else, this is the table that shows it.
    std::printf("  idx   bit   isLocal  hPawn        team  entity                name\n");
    int found = 0;
    for (int chunk_i = 0; chunk_i < 8 && found < 40; ++chunk_i) {
        const std::uintptr_t list = p.read<std::uintptr_t>(g.client() + off.dwEntityList);
        const std::uintptr_t chunk = p.read<std::uintptr_t>(
            list + off.entChunkBase + off.entChunkStride * static_cast<std::uintptr_t>(chunk_i));
        if (!chunk) continue;
        std::vector<unsigned char> buf(static_cast<std::size_t>(0x200) * off.entStride);
        if (!p.read_raw(chunk, buf.data(), buf.size())) continue;

        for (int s = 0; s <= static_cast<int>(off.entChunkMask) && found < 40; ++s) {
            std::uintptr_t e = 0;
            std::memcpy(&e, buf.data() + static_cast<std::size_t>(s) * off.entStride, sizeof e);
            if (!e) continue;
            if (p.read<std::uintptr_t>(e) != ctrl_vt) continue;

            const int idx = (chunk_i << off.entChunkShift) | s;
            const int bit = (idx & static_cast<int>(off.entChunkMask)) - 1;
            const int is_local = p.read<std::uint8_t>(e + off.m_bIsLocalPlayerController, 0);
            const std::uint32_t hp_handle = p.read<std::uint32_t>(e + off.m_hPlayerPawn, 0);
            const std::uintptr_t pwn = g.entity(static_cast<int>(hp_handle & 0x7FFF));
            char name[40] = {};
            const std::uintptr_t sp = p.read<std::uintptr_t>(e + off.m_sSanitizedPlayerName);
            if (sp) p.read_raw(sp, name, sizeof name - 1);

            std::printf("  %4d  %4d  %6d   0x%08X %5d  0x%012llX  %s%s\n",
                        idx, bit, is_local, hp_handle, pwn ? g.team_of(pwn) : 0,
                        static_cast<unsigned long long>(e), name,
                        (e == ctrl) ? "   <- local controller" : "");
            ++found;
        }
    }
    if (!found)
        std::printf("  (no controllers in the list - menu, or mid-connection)\n");
    return 0;
}

// Is 0x1EB8 really the spotted state on this build, and which mask bit is ours?
//
// Both questions are answered the same way: by comparing the field against
// something we can see for ourselves. `m_bSpotted` should be false for a pawn
// behind our back and true for a pawn we are staring at; a bit that follows our
// own camera will be set far more often for pawns in front of us than behind.
//   plate.exe --bitcheck 30      (play a normal round while it runs)
inline int run_bitcheck(const Offsets& off, int seconds) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("bitcheck: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("bitcheck: no client.dll\n"); return 1; }

    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);
    std::printf("bitcheck: %d s, play normally - look at enemies, then break line of sight.\n",
                seconds);

    struct Row {
        int idx = -1;
        int n = 0, on = 0, spot = 0, masknz = 0, mine = 0;
        float dist = 0.f;
    };
    std::vector<Row> rows;

    long bit_front[64] = {}, bit_front_set[64] = {};
    long bit_back[64] = {}, bit_back_set[64] = {};
    int samples = 0;

    std::uintptr_t pawn = 0;
    int team = 0;
    std::uint64_t last_scan = 0;
    const std::uint64_t end = GetTickCount64() + static_cast<std::uint64_t>(seconds) * 1000;

    while (GetTickCount64() < end) {
        const std::uint64_t now = GetTickCount64();
        if (now - last_scan > 300) {
            last_scan = now;
            g.scan_all();
            if (!g.local_player(pawn, team)) { Sleep(70); continue; }
        }
        if (!pawn) { Sleep(70); continue; }

        const Cam cam = g.camera(pawn, 0.f);
        const Vec3 eye = cam.eye;
        const float pr = cam.angles.x * kDeg2Rad;
        const float yr = cam.angles.y * kDeg2Rad;
        const Vec3 fwd{ std::cos(pr) * std::cos(yr), std::cos(pr) * std::sin(yr), -std::sin(pr) };

        const auto ents = g.snapshot(team, pawn, true);
        const int slot = g.player_slot();
        for (const Entity& e : ents) {
            const Vec3 d = e.origin - eye;
            const float len = d.length();
            if (len < 1.f) continue;
            const float dot = (d.x * fwd.x + d.y * fwd.y + d.z * fwd.z) / len;

            Vec2 sp{};
            const bool on = dot > 0.f &&
                            cam.project(e.body_ok ? e.head : e.origin, sp,
                                        static_cast<float>(sw), static_cast<float>(sh)) &&
                            sp.x >= 0.f && sp.y >= 0.f &&
                            sp.x < static_cast<float>(sw) && sp.y < static_cast<float>(sh);

            const Game::VisInfo v = g.visibility(e.pawn, slot);

            Row* r = nullptr;
            for (Row& x : rows) if (x.idx == e.index) { r = &x; break; }
            if (!r) { rows.push_back(Row{}); r = &rows.back(); r->idx = e.index; }
            r->n++;
            r->dist = units_to_metres(len);
            if (on) r->on++;
            if (v.spotted) r->spot++;
            if (v.mask) r->masknz++;
            if (v.mine) r->mine++;

            if (dot > 0.35f) {
                for (int b = 0; b < 64; ++b) {
                    ++bit_front[b];
                    if ((v.mask >> b) & 1ull) ++bit_front_set[b];
                }
            } else if (dot < -0.35f) {
                for (int b = 0; b < 64; ++b) {
                    ++bit_back[b];
                    if ((v.mask >> b) & 1ull) ++bit_back_set[b];
                }
            }
        }
        ++samples;
        Sleep(70);
    }

    const int slot_used = g.player_slot();
    std::printf("\n  %d samples   controller index %d   observer bit %d\n\n",
                samples, g.viewer_slot(), slot_used);
    std::printf("  idx  dist   n   onscreen   bSpotted   mask!=0    mine\n");
    std::sort(rows.begin(), rows.end(), [](const Row& a, const Row& b) { return a.idx < b.idx; });
    for (const Row& r : rows) {
        std::printf("  %4d %4.0fm %4d   %5.0f%%     %5.0f%%     %5.0f%%   %5.0f%%\n",
                    r.idx, static_cast<double>(r.dist), r.n,
                    100.0 * r.on / std::max(1, r.n),
                    100.0 * r.spot / std::max(1, r.n),
                    100.0 * r.masknz / std::max(1, r.n),
                    100.0 * r.mine / std::max(1, r.n));
    }

    struct Best { int bit; double front, back, score; long n; };
    std::vector<Best> best;
    for (int b = 0; b < 64; ++b) {
        if (bit_front_set[b] + bit_back_set[b] < 5) continue;
        const double fr = bit_front[b] ? 100.0 * bit_front_set[b] / bit_front[b] : 0.0;
        const double bk = bit_back[b] ? 100.0 * bit_back_set[b] / bit_back[b] : 0.0;
        best.push_back({ b, fr, bk, fr - bk, bit_front_set[b] + bit_back_set[b] });
    }
    std::sort(best.begin(), best.end(), [](const Best& a, const Best& b) {
        return a.score > b.score;
    });

    std::printf("\n  bit  in-front%%  behind%%   diff   appearances\n");
    for (std::size_t i = 0; i < best.size() && i < 12; ++i)
        std::printf("  %3d   %6.1f   %6.1f  %6.1f     %5ld\n",
                    best[i].bit, best[i].front, best[i].back, best[i].score, best[i].n);

    std::printf("\n  A bit that is 'mine' is set much more often for pawns in front of my\n"
                "  camera than behind it. Teammate bits do not care where I look.\n");
    return 0;
}

// What the engine thinks the rendered field of view is. Client schema has no
// plain fov number, so this prints every candidate that could feed it - the
// scoped flag, the sensitivity zoom factor, and any float in fov range near it -
// unscoped and scoped. Run it once standing still, once looking through a scope.
//   plate.exe --fovprobe 20
inline int run_fovprobe(const Offsets& off, int seconds) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("fovprobe: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("fovprobe: no client.dll\n"); return 1; }

    std::printf("fovprobe: %d s - run it unscoped for a few seconds, then scope in.\n\n",
                seconds);
    std::printf("  time  scoped  sensAdjust   derived fov   floats in 3..179 near +0x149C\n");

    const std::uint64_t end = GetTickCount64() + static_cast<std::uint64_t>(seconds) * 1000;
    int last_key = -1;
    while (GetTickCount64() < end) {
        std::uintptr_t pawn = 0;
        int team = 0;
        if (!g.local_player(pawn, team)) { Sleep(150); continue; }

        const int scoped = p.read<std::uint8_t>(pawn + off.m_bIsScoped, 0);
        const float adj = p.read<float>(pawn + off.m_flFOVSensitivityAdjust, 0.f);
        const float fov = g.view_fov(pawn);

        // Only print when something changed, so a 20 s run fits on one screen.
        const int key = scoped * 1000 + static_cast<int>(adj * 1000.f);
        if (key != last_key) {
            last_key = key;
            char fovbuf[160] = "-";
            std::size_t at = 0;
            for (std::uint64_t o = off.m_flFOVSensitivityAdjust - 0x40;
                 o <= off.m_flFOVSensitivityAdjust + 0x40 && at + 14 < sizeof fovbuf; o += 4) {
                const float v = p.read<float>(pawn + o, 0.f);
                if (!(v >= 3.f && v <= 179.f)) continue;
                at += static_cast<std::size_t>(std::snprintf(
                    fovbuf + at, sizeof fovbuf - at, "+%03llX=%.3f ",
                    static_cast<unsigned long long>(o), static_cast<double>(v)));
            }
            std::printf("  %5llu   %d     %8.4f     %8.2f      %s\n",
                        static_cast<unsigned long long>(GetTickCount64() % 100000),
                        scoped, static_cast<double>(adj), static_cast<double>(fov), fovbuf);
        }
        Sleep(120);
    }
    std::printf("\n  fov = anchorScale * sensAdjust, where anchorScale is learned while\n"
                "  unscoped (0.6667 -> 90 deg on this build, i.e. scale 135). Scope in:\n"
                "  a sensAdjust near 0.30 is the first zoom (~40 deg), near 0.07 the\n"
                "  second (~10 deg). If a scoped row keeps sensAdjust at the unscoped\n"
                "  value, the zoom is not visible in this field and fov stays 90.\n");
    return 0;
}

// Cost of the draw path itself, with no game attached: builds the demo scene and
// times `draw_esp` into a real ImGui draw list, skeleton on and off. This is the
// number that decides whether the overlay is cheap or is eating frame time, and
// it is measurable without a match.
//   plate.exe --uibench
// ---- offline ESP visual -------------------------------------------------
//
// draw_esp produces ImGui triangles and nothing else: no window, no GPU, no
// game. So the fastest way to actually *look* at the skeleton is to rasterise
// those triangles ourselves. `--espshot out.raw` renders the demo scene and
// writes raw BGRA (W*H*4) for a five-line PowerShell conversion to PNG, which
// makes "does the skeleton look like a body" a thing that can be checked
// between matches instead of during one.

inline void fill_tri(std::vector<std::uint32_t>& px, int W, int H,
                     const ImVec2& a, const ImVec2& b, const ImVec2& c, ImU32 col) {
    const float minx = std::min(a.x, std::min(b.x, c.x));
    const float maxx = std::max(a.x, std::max(b.x, c.x));
    const float miny = std::min(a.y, std::min(b.y, c.y));
    const float maxy = std::max(a.y, std::max(b.y, c.y));

    const int x0 = std::max(0, static_cast<int>(std::floor(minx)));
    const int x1 = std::min(W, static_cast<int>(std::ceil(maxx)) + 1);
    const int y0 = std::max(0, static_cast<int>(std::floor(miny)));
    const int y1 = std::min(H, static_cast<int>(std::ceil(maxy)) + 1);
    if (x0 >= x1 || y0 >= y1) return;

    const float area = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
    if (std::fabs(area) < 1e-6f) return;
    const float inv = 1.f / area;

    const float sr = static_cast<float>((col >> IM_COL32_R_SHIFT) & 0xFF);
    const float sg = static_cast<float>((col >> IM_COL32_G_SHIFT) & 0xFF);
    const float sb = static_cast<float>((col >> IM_COL32_B_SHIFT) & 0xFF);
    const float sa = static_cast<float>((col >> IM_COL32_A_SHIFT) & 0xFF) / 255.f;
    if (sa <= 0.f) return;

    for (int y = y0; y < y1; ++y) {
        const float py = static_cast<float>(y) + 0.5f;
        for (int x = x0; x < x1; ++x) {
            const float pxx = static_cast<float>(x) + 0.5f;
            const float w0 = ((b.x - pxx) * (c.y - py) - (b.y - py) * (c.x - pxx)) * inv;
            const float w1 = ((c.x - pxx) * (a.y - py) - (c.y - py) * (a.x - pxx)) * inv;
            const float w2 = 1.f - w0 - w1;
            if (w0 < -1e-4f || w1 < -1e-4f || w2 < -1e-4f) continue;

            std::uint32_t& d = px[static_cast<std::size_t>(y) * W + x];
            const float dr = static_cast<float>((d >> 16) & 0xFF);
            const float dg = static_cast<float>((d >> 8) & 0xFF);
            const float db = static_cast<float>(d & 0xFF);
            const float r = sr * sa + dr * (1.f - sa);
            const float g = sg * sa + dg * (1.f - sa);
            const float bb = sb * sa + db * (1.f - sa);
            d = (0xFFu << 24) | (static_cast<std::uint32_t>(r) << 16) |
                (static_cast<std::uint32_t>(g) << 8) | static_cast<std::uint32_t>(bb);
        }
    }
}

inline int run_espshot(const Offsets&, const char* path) {
    IMGUI_CHECKVERSION();
    ImGui::CreateContext();
    ImGuiIO& io = ImGui::GetIO();
    const int W = 1000, H = 640;
    io.DisplaySize = ImVec2(static_cast<float>(W), static_cast<float>(H));
    io.DeltaTime = 1.f / 60.f;
    io.Fonts->AddFontDefault();
    io.Fonts->Build();
    ImGui::NewFrame();

    // Built to expose the details that break: one close, one mid, one far, one
    // faded (not visible), one behind the camera for the edge arrow.
    std::vector<Entity> ents;
    const float dist[3] = { 120.f, 210.f, 360.f };
    const float side[3] = { -48.f, 42.f, 118.f };
    for (int i = 0; i < 3; ++i) {
        Entity e;
        e.index = i + 1;
        e.health = 100 - i * 34;
        e.team = 3;
        e.origin = { dist[i], side[i], 0.f };
        demo_body(e, e.origin);
        e.visible = (i != 1);
        ents.push_back(e);
    }
    {
        Entity e;
        e.index = 4;
        e.health = 100;
        e.team = 3;
        e.origin = { -260.f, -40.f, 0.f };
        demo_body(e, e.origin);
        e.visible = false;
        ents.push_back(e);
    }

    Cam cam;
    cam.eye = { 0.f, 0.f, 0.f };
    cam.angles = { 0.f, 0.f, 0.f };
    cam.use_matrix = false;

    EspCfg cfg;
    cfg.offscreen = true;
    cfg.skel_joints = true;

    ImDrawList* dl = ImGui::GetBackgroundDrawList();
    const int drawn = draw_esp(dl, ents, cam, cfg, static_cast<float>(W), static_cast<float>(H), 1);
    ImGui::Render();

    std::vector<std::uint32_t> px(static_cast<std::size_t>(W) * H, 0xFF23252Au);
    const ImDrawData* dd = ImGui::GetDrawData();
    int tris = 0;
    for (int li = 0; li < dd->CmdListsCount; ++li) {
        const ImDrawList* cl = dd->CmdLists[li];
        for (int ci = 0; ci < cl->CmdBuffer.Size; ++ci) {
            const ImDrawCmd& cmd = cl->CmdBuffer[ci];
            if (cmd.UserCallback) continue;
            for (unsigned e = 0; e + 2 < cmd.ElemCount; e += 3) {
                const ImDrawIdx* idx = cl->IdxBuffer.Data + cmd.IdxOffset + e;
                const ImDrawVert& v0 = cl->VtxBuffer.Data[cmd.VtxOffset + idx[0]];
                const ImDrawVert& v1 = cl->VtxBuffer.Data[cmd.VtxOffset + idx[1]];
                const ImDrawVert& v2 = cl->VtxBuffer.Data[cmd.VtxOffset + idx[2]];
                fill_tri(px, W, H, v0.pos, v1.pos, v2.pos, v0.col);
                ++tris;
            }
        }
    }

    std::FILE* f = nullptr;
    if (fopen_s(&f, path, "wb") != 0 || !f) {
        std::printf("espshot: cannot write %s\n", path);
        ImGui::DestroyContext();
        return 1;
    }
    std::fwrite(px.data(), 4, px.size(), f);
    std::fclose(f);
    ImGui::DestroyContext();

    std::printf("espshot: %s  %dx%d BGRA  %d bodies, %d triangles\n", path, W, H, drawn, tris);
    return 0;
}

inline int run_uibench(const Offsets&) {
    IMGUI_CHECKVERSION();
    ImGui::CreateContext();
    ImGuiIO& io = ImGui::GetIO();
    io.DisplaySize = ImVec2(1366.f, 768.f);
    io.DeltaTime = 1.f / 60.f;
    io.Fonts->AddFontDefault();
    io.Fonts->Build();
    ImGui::NewFrame();

    std::vector<Entity> ents;
    Mat4 vm{};
    Vec3 eye{};
    make_demo_scene(ents, vm, eye, 1366.f / 768.f);

    Cam cam;
    cam.eye = eye;
    cam.vm = vm;
    cam.use_matrix = true;

    EspCfg cfg;
    ImDrawList* dl = ImGui::GetBackgroundDrawList();

    LARGE_INTEGER f{}, a{}, b{};
    QueryPerformanceFrequency(&f);
    const auto time_it = [&](const char* name, int iters, const std::function<void()>& fn) {
        QueryPerformanceCounter(&a);
        for (int i = 0; i < iters; ++i) fn();
        QueryPerformanceCounter(&b);
        const double us = (static_cast<double>(b.QuadPart - a.QuadPart) * 1e6 /
                           static_cast<double>(f.QuadPart)) / iters;
        std::printf("  %-28s %8.1f us/frame\n", name, us);
    };

    std::printf("uibench: demo scene, %zu bodies, 1366x768\n\n", ents.size());

    time_it("draw_esp full", 2000, [&] { draw_esp(dl, ents, cam, cfg, 1366.f, 768.f, -1); });

    cfg.skeleton = false;
    time_it("draw_esp no skeleton", 2000, [&] { draw_esp(dl, ents, cam, cfg, 1366.f, 768.f, -1); });

    cfg.box = false;
    cfg.health = false;
    cfg.hp_text = false;
    cfg.distance = false;
    cfg.head_dot = false;
    time_it("draw_esp nothing on", 2000, [&] { draw_esp(dl, ents, cam, cfg, 1366.f, 768.f, -1); });

    std::printf("\n  a frame at 60 fps is 16667 us, so even the full path is noise.\n");
    ImGui::EndFrame();
    ImGui::DestroyContext();
    return 0;
}

// Where the local player controller actually sits in the entity list, and what
// classes share the list with it. Needed because the visibility mask is indexed
// by the controller's slot, not by the pawn's index.
//   plate.exe --slots
inline int run_slots(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("slots: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("slots: no client.dll\n"); return 1; }

    const std::uintptr_t ctrl = g.local_controller();
    std::uintptr_t pawn = 0;
    int team = 0;
    g.local_player(pawn, team);

    const std::uintptr_t ctrl_vt = ctrl ? p.read<std::uintptr_t>(ctrl) : 0;
    std::printf("controller 0x%llX  vtable 0x%llX   local pawn 0x%llX team %d\n\n",
                static_cast<unsigned long long>(ctrl),
                static_cast<unsigned long long>(ctrl_vt),
                static_cast<unsigned long long>(pawn), team);

    // Index of our own pawn, so a controller can be found by the handle it holds
    // rather than by pointer identity - the controller is not in this list.
    int pawn_idx = 0;
    for (int i = 1; i <= 4096; ++i) {
        if (g.entity(i) == pawn) { pawn_idx = i; break; }
    }
    std::printf("  our pawn sits at entity index %d\n", pawn_idx);
    if (ctrl) {
        const std::uint32_t h = p.read<std::uint32_t>(ctrl + off.m_hPlayerPawn);
        std::printf("  controller m_hPlayerPawn raw 0x%08X -> entry %d\n",
                    h, h & 0x7FFF);
    }

    std::printf("\n  slot  entity               vtable               team hp   hPlayerPawn\n");
    int found = 0;
    for (int i = 1; i <= 4096; ++i) {
        const std::uintptr_t e = g.entity(i);
        if (!e) continue;
        const std::uintptr_t vt = p.read<std::uintptr_t>(e);
        const std::uint32_t h = p.read<std::uint32_t>(e + off.m_hPlayerPawn);
        const bool ctrl_like = (ctrl_vt && vt == ctrl_vt) ||
                               (pawn_idx != 0 && (h & 0x7FFFu) == static_cast<std::uint32_t>(pawn_idx));
        if (!ctrl_like) continue;
        ++found;
        std::printf("  %4d  0x%016llX   0x%016llX  %3d %3d  0x%08X%s\n", i,
                    static_cast<unsigned long long>(e),
                    static_cast<unsigned long long>(vt),
                    g.team_of(e), g.health_of(e), h,
                    (e == ctrl) ? "   <- controller" : "");
    }
    std::printf("\n  %d controller-shaped slot(s)\n", found);
    return 0;
}

// Prints what the engine says about visibility, one row per enemy: the raw
// m_bSpotted byte, the whole 64-bit m_bSpottedByMask, and the resulting verdict.
// Run it with an enemy in the open, then behind cover - the mask must follow, or
// the field offset is wrong on this build.
//   plate.exe --vis
inline int run_vis(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("vis: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("vis: no client.dll\n"); return 1; }

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) { std::printf("vis: no local player - join a round\n"); return 2; }

    g.scan_all();
    const int slot = g.player_slot();
    std::printf("local pawn 0x%llX team %d\n",
                static_cast<unsigned long long>(pawn), team);
    std::printf("controller index %d -> observer bit %d %s\n\n",
                g.viewer_slot(), slot,
                slot >= 0 ? "(our bit: only our own eyes count)"
                          : "(unresolved: falling back to m_bSpotted)");

    const auto ents = g.snapshot(team, pawn);
    std::printf("  idx   hp   dist   bSpotted  mask                 bits       mine\n");
    for (const Entity& e : ents) {
        const Game::VisInfo v = g.visibility(e.pawn, slot);
        char bits[96] = "-";
        if (v.mask) {
            std::size_t at = 0;
            for (int b = 0; b < 64 && at + 4 < sizeof bits; ++b)
                if ((v.mask >> b) & 1ull) {
                    bits[at++] = static_cast<char>('0' + (b % 10));
                    bits[at++] = ' ';
                }
            bits[at] = 0;
        }
        std::printf("  %3d  %3d  %4dm      %s    0x%016llX   %-9s  %s\n",
                    e.index, e.health,
                    static_cast<int>(units_to_metres(dist_units(g.eye_position(pawn), e.origin))),
                    v.spotted ? "yes" : " no",
                    static_cast<unsigned long long>(v.mask),
                    bits,
                    e.visible ? "yes" : " no");
    }
    std::printf("\n  %zu enemy pawn(s). mine = the bit for our own observer slot (%d),\n"
                "  so a teammate seeing the body does not light it up. Use --bitcheck\n"
                "  in a round to confirm the bit against where you are actually looking.\n",
                ents.size(), slot);

    // Evidence behind the wall check, in the same run: how often this bit was set
    // while a pawn was in front of us versus behind us.
    {
        int front = 0, back = 0, front_set = 0, back_set = 0;
        const int bits[2] = { slot, g.derived_slot() };
        for (int i = 0; i < 2; ++i) {
            if (bits[i] < 0) continue;
            g.bit_scores(front, back, front_set, back_set, bits[i]);
            std::printf("\n  bit %2d  in front %d/%d set   behind %d/%d set%s\n",
                        bits[i], front_set, front, back_set, back,
                        (i == 0) ? "   <- in use" : "   <- derived");
        }
        if (slot < 0)
            std::printf("\n  no slot resolved yet: this frame used m_bSpotted, not the mask bit.\n");
    }
    return 0;
}

// MSVC x64 class name behind a vtable pointer. vtable[-1] is the
// RTTICompleteObjectLocator, whose pTypeDescriptor is an RVA from the module
// base, and the type descriptor's name starts 16 bytes in.
//
// This is the only way to know for certain that a vtable is "the player pawn"
// rather than a guess based on which slot it occupies.
inline const char* rtti_name(Process& p, const Game& g, std::uintptr_t vt) {
    static char buf[4][64];
    static int which = 0;
    char* out = buf[which % 4];
    ++which;
    std::snprintf(out, 64, "?");

    const std::uintptr_t col = p.read<std::uintptr_t>(vt - 8);
    if (col < g.client() || col >= g.client() + g.client_size()) return out;

    const std::uint32_t td_rva = p.read<std::uint32_t>(col + 12);
    if (!td_rva) return out;

    const std::uintptr_t td = g.client() + td_rva;
    char name[64] = {};
    if (!p.read_raw(td + 16, name, sizeof name - 1)) return out;
    name[sizeof name - 1] = 0;
    std::snprintf(out, 64, "%s", name);
    return out;
}

// Per-chunk entity table walk, with stride candidates side by side. Answers
// "is the chunk pointer wrong, or the element stride, or the range" without a
// debugger, and does not need a local player - it is pure list geometry.
//   plate.exe --chunks
inline int run_chunks(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("chunks: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("chunks: no client.dll\n"); return 1; }

    const std::uintptr_t list = p.read<std::uintptr_t>(g.client() + off.dwEntityList);
    if (!list) { std::printf("chunks: entity list pointer is null\n"); return 2; }

    const std::uintptr_t lo = g.client();
    const std::uintptr_t hi = lo + g.client_size();
    const int shift  = static_cast<int>(off.entChunkShift);
    const int span   = static_cast<int>(off.entChunkMask) + 1;

    const std::uint32_t strides[3] = { 0x70u, 0x78u, 0x80u };

    std::printf("entity list 0x%llX  shift %d  mask 0x%llX  span %d\n\n",
                static_cast<unsigned long long>(list), shift,
                static_cast<unsigned long long>(off.entChunkMask), span);
    std::printf("  chunk   chunk ptr            index range      ");
    for (std::uint32_t s : strides) std::printf("  stride 0x%02X  ", s);
    std::printf("\n");

    for (int i = 0; i < 32; ++i) {
        const std::uintptr_t chunk = p.read<std::uintptr_t>(
            list + off.entChunkBase + off.entChunkStride * static_cast<std::uintptr_t>(i));
        const int base = i << shift;

        std::printf("   %2d     0x%016llX   %5d..%-5d   ",
                    i, static_cast<unsigned long long>(chunk), base, base + span - 1);

        if (chunk < 0x10000ull || chunk >= 0x00007F0000000000ull) { std::printf("        -                -                -\n"); continue; }

        for (std::uint32_t stride : strides) {
            std::vector<unsigned char> buf(static_cast<std::size_t>(span) * stride);
            if (!p.read_raw(chunk, buf.data(), buf.size())) { std::printf("        read failed      "); continue; }
            int hits = 0;
            for (int slot = 0; slot < span; ++slot) {
                std::uintptr_t e = 0;
                std::memcpy(&e, buf.data() + static_cast<std::size_t>(slot) * stride, sizeof e);
                if (!e) continue;
                const std::uintptr_t vt = p.read<std::uintptr_t>(e);
                if (vt >= lo && vt < hi) ++hits;
            }
            std::printf("      %4d          ", hits);
        }
        std::printf("\n");
    }

    std::printf("\n  hits = slots whose entity vtable lands in client.dll. The correct\n"
                "  stride is the column with hits; a wrong one drifts 8 bytes per slot\n"
                "  and only lands by accident near the start of the chunk.\n");

    // Which vtables are actually in there, and which class the local pawn is.
    // If every player pawn shares one vtable and ours is a different one, the
    // scan's class filter is rejecting the whole lobby.
    {
        std::uintptr_t pawn = 0;
        int team = 0;
        const bool have_local = g.local_player(pawn, team);
        const std::uintptr_t ref_vt = have_local ? p.read<std::uintptr_t>(pawn) : 0;
        std::printf("\n  local pawn 0x%016llX  team %d  vtable 0x%016llX\n",
                    static_cast<unsigned long long>(pawn), team,
                    static_cast<unsigned long long>(ref_vt));

        struct VtCount { std::uintptr_t vt; int n; };
        std::vector<VtCount> seen;

        for (int i = 0; i < 32; ++i) {
            const std::uintptr_t chunk = p.read<std::uintptr_t>(
                list + off.entChunkBase + off.entChunkStride * static_cast<std::uintptr_t>(i));
            if (chunk < 0x10000ull || chunk >= 0x00007F0000000000ull) continue;
            std::vector<unsigned char> buf(static_cast<std::size_t>(span) * 0x70u);
            if (!p.read_raw(chunk, buf.data(), buf.size())) continue;
            for (int slot = 0; slot < span; ++slot) {
                std::uintptr_t e = 0;
                std::memcpy(&e, buf.data() + static_cast<std::size_t>(slot) * 0x70u, sizeof e);
                if (!e) continue;
                const std::uintptr_t vt = p.read<std::uintptr_t>(e);
                if (vt < lo || vt >= hi) continue;
                bool hit = false;
                for (VtCount& v : seen) if (v.vt == vt) { ++v.n; hit = true; break; }
                // 64, not 16: this table is the diagnostic that has to be trusted
                // when someone asks "are all the players in the list". A display
                // cap that silently truncates is the same mistake as a scan cap.
                if (!hit && seen.size() < 64) seen.push_back({ vt, 1 });
            }
        }

        std::printf("\n  distinct vtables across the whole list:\n");
        for (const VtCount& v : seen)
            std::printf("    0x%016llX  x%-3d %-46s %s\n",
                        static_cast<unsigned long long>(v.vt), v.n, rtti_name(p, g, v.vt),
                        v.vt == ref_vt ? "<- ours" : "");

        // Every entity the list offers, unfiltered: class, health, team, origin.
        // "11 pawns but all hp 0" and "1 pawn total" look the same from the
        // filtered side, and they have opposite fixes.
        std::printf("\n  idx   vtable               hp/max  life   team  origin\n");
        for (int i = 0; i < 32; ++i) {
            const std::uintptr_t chunk = p.read<std::uintptr_t>(
                list + off.entChunkBase + off.entChunkStride * static_cast<std::uintptr_t>(i));
            if (chunk < 0x10000ull || chunk >= 0x00007F0000000000ull) continue;
            std::vector<unsigned char> buf(static_cast<std::size_t>(span) * 0x70u);
            if (!p.read_raw(chunk, buf.data(), buf.size())) continue;
            for (int slot = 0; slot < span; ++slot) {
                std::uintptr_t e = 0;
                std::memcpy(&e, buf.data() + static_cast<std::size_t>(slot) * 0x70u, sizeof e);
                if (!e) continue;
                const std::uintptr_t vt = p.read<std::uintptr_t>(e);
                if (vt < lo || vt >= hi) continue;
                const Game::PawnScalars s = g.read_pawn(e);
                const Vec3 o = g.origin_of(e);
                std::printf("  %4d  0x%016llX  %3d/%3d  %d   %2d  %.0f %.0f %.0f%s\n",
                            (i << shift) + slot, static_cast<unsigned long long>(vt),
                            s.health, s.max_health, s.life, s.team, o.x, o.y, o.z,
                            s.ok ? "" : "   (scalars unreadable)");
            }
        }
    }
    return 0;
}

// Compile stamp. Answers "am I even running the build I just copied" before any
// other question, because that is the cheapest way to waste an evening.
inline const char* build_stamp() { return __DATE__ " " __TIME__; }

// A one-second ticker of everything the overlay decides, in the overlay's own
// path. `--why` gives a snapshot; this gives the timeline, which is what a
// "it only shows five and the aim does not lock" report actually needs.
//   plate.exe --live 15
inline int run_live(const Offsets& off, const EspCfg& esp, const AimCfg& aim, int seconds) {
    Process proc;
    if (!proc.attach(L"cs2.exe")) { std::printf("live: cs2.exe not running\n"); return 1; }
    Game g(proc, off);
    if (!g.ok()) { std::printf("live: no client.dll\n"); return 1; }

    std::printf("live: build %s   %d s   esp.vis_mode %d   teammates %d   fov %.0f\n\n",
                build_stamp(), seconds, esp.vis_mode, esp.teammates ? 1 : 0,
                static_cast<double>(aim.fov_px));
    std::printf("   t   pawn        team  cand  drawn  en  tm   aim: target  px    note\n");
    std::printf("  --   ----------  ----  ----  -----  --  --   ----------------------\n");

    for (int t = 0; t < seconds; ++t) {
        g.scan_world();

        std::uintptr_t pawn = 0;
        int team = 0;
        if (!g.local_player(pawn, team)) {
            std::printf("%4d   (no local player - menu, death, or not spawned)\n", t);
            Sleep(1000);
            continue;
        }

        const auto ents = g.snapshot(team, pawn, /*force=*/true, /*sparse=*/false,
                                     /*drops=*/nullptr, /*include_team=*/esp.teammates);
        int en = 0, tm = 0;
        for (const Entity& e : ents) (e.friendly ? tm : en)++;
        const auto cands = g.cand_snapshot();

        // The same solve the aim thread runs, so the number here is the number
        // the aimbot will act on - not a second opinion.
        Cam cam = g.camera(pawn, 0.f);   // solve against the angle the mouse controls
        AimInput in;
        in.cam = cam;
        in.punch = cam.punch;
        in.ents = ents;
        const AimResult r = compute_move(in, aim,
                                         static_cast<float>(GetSystemMetrics(SM_CXSCREEN)),
                                         static_cast<float>(GetSystemMetrics(SM_CYSCREEN)),
                                         0.f, 0.f, -1);

        std::printf("%4d   %p  %d     %2zu    %2zu  %2d  %2d", t,
                    reinterpret_cast<void*>(pawn), team, cands.size(), ents.size(), en, tm);
        if (r.hit) {
            std::printf("   idx %d   %.1f px\n", r.index, static_cast<double>(r.fov_dist));
        } else {
            // Outside the fov there is no solve, so report the nearest enemy to
            // the crosshair anyway: that number says whether the radius is too
            // small, the projection is off, or the crosshair is simply elsewhere.
            float best = 1e18f;
            for (const Entity& e : ents) {
                if (e.friendly) continue;
                Vec2 px{};
                const Vec3 pt = e.body_ok ? e.head : (e.bones[kHead].x == 0.f ? e.origin : e.bones[kHead]);
                if (!in.cam.project(pt, px, static_cast<float>(GetSystemMetrics(SM_CXSCREEN)),
                                    static_cast<float>(GetSystemMetrics(SM_CYSCREEN))))
                    continue;
                const float dx = px.x - static_cast<float>(GetSystemMetrics(SM_CXSCREEN)) * 0.5f;
                const float dy = px.y - static_cast<float>(GetSystemMetrics(SM_CYSCREEN)) * 0.5f;
                const float d = std::sqrt(dx * dx + dy * dy);
                if (d < best) best = d;
            }
            if (best < 1e17f) std::printf("   none in fov, nearest %.0f px\n", static_cast<double>(best));
            else std::printf("   none in fov, no enemy on screen\n");
        }
        Sleep(1000);
    }
    return 0;
}

// What the overlay actually loaded, after migration and defaults. Answers "why
// does the panel not match what I saved" without reading the file by hand.
//   plate.exe --cfg
inline int run_cfg(const EspCfg& e, const AimCfg& a) {
    std::printf("effective settings   (build %s)\n\n", build_stamp());
    std::printf("  esp.vis_mode      %d   %s\n", e.vis_mode,
                e.vis_mode == 0 ? "all pawns, no mask read"
                                : e.vis_mode == 1 ? "all, unseen faded" : "only seen");
    std::printf("  esp.teammates     %d   %s\n", e.teammates ? 1 : 0,
                e.teammates ? "own side drawn" : "enemies only");
    std::printf("  esp.max_dist_m    %.0f%s\n", e.max_dist_m, e.max_dist_m <= 0.f ? "  (unlimited)" : "");
    std::printf("  esp.smooth_ms     %.0f\n", e.smooth_ms);
    std::printf("  esp.ghost_ms      %.0f   last-known box after the server stops sending\n",
                e.ghost_ms);
    std::printf("\n");
    std::printf("  aim.enabled       %d\n", a.enabled ? 1 : 0);
    std::printf("  aim.fov_px        %.0f   acquisition radius\n", a.fov_px);
    std::printf("  aim.smooth        %.1f   frames to converge (1 = lock)\n", a.smooth);
    std::printf("  aim.lead          %.1f   frames of target motion\n", a.lead);
    std::printf("  aim.settle_px     %.1f\n", a.settle_px);
    std::printf("  aim.realtime_ease %d\n", a.realtime_ease ? 1 : 0);
    std::printf("  aim.key           %d\n", a.key);
    std::printf("  aim.triggerbot    %d\n", a.triggerbot ? 1 : 0);
    std::printf("  aim.visible_only  %d\n", a.visible_only ? 1 : 0);
    std::printf("  aim.invert_y      %d\n", a.invert_y ? 1 : 0);
    std::printf("  aim.recoil_cam    %.1f   unused by the solver - aim solves the raw\n"
                "                          eye angle, the esp has its own recoil_cam\n",
                static_cast<double>(a.recoil_cam));
    std::printf("\n  source: plate.cfg (defaults where a key is absent)\n");
    return 0;
}

// The solver, against live geometry, with the returned counts fed back into the
// angles the way the game applies them. Prints one line per tick, so "the aimbot
// is ass" becomes either "no target inside the fov" or "it lands in N ticks".
//   plate.exe --aimprobe
inline int run_aimprobe(const Offsets& off, const AimCfg& cfg) {
    Process proc;
    if (!proc.attach(L"cs2.exe")) { std::printf("aimprobe: cs2.exe not running\n"); return 1; }
    Game g(proc, off);
    if (!g.ok()) { std::printf("aimprobe: no client.dll\n"); return 1; }

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) { std::printf("aimprobe: no local player\n"); return 2; }

    g.scan_all();

    Cam cam = g.camera(pawn, 0.f);
    AimInput in;
    in.cam = cam;
    in.punch = cam.punch;
    in.ents = g.snapshot(team, pawn, /*force=*/true, /*sparse=*/true);

    std::printf("aimprobe: %zu enemy pawn(s), fov cap %.0f px, screen centre\n", in.ents.size(), cfg.fov_px);

    // Report each target's pixel distance from the crosshair before simulating:
    // this is the number that says whether the fov is the problem.
    for (const Entity& e : in.ents) {
        Vec2 px{};
        const Vec3 pt = e.body_ok ? e.head : (e.bones[kHead].x == 0.f ? e.origin : e.bones[kHead]);
        if (!cam.project(pt, px, 1366.f, 768.f)) { std::printf("  idx %4d  off screen\n", e.index); continue; }
        const float dx = px.x - 683.f, dy = px.y - 384.f;
        std::printf("  idx %4d  pixel %.0f,%.0f  fovdist %.0f  %s\n", e.index, px.x, px.y,
                    std::sqrt(dx * dx + dy * dy),
                    std::sqrt(dx * dx + dy * dy) <= cfg.fov_px ? "inside fov" : "OUTSIDE fov");
    }

    std::printf("\n  tick   fovdist   dx   dy   hit\n");

    // Point the *simulated* camera 12 degrees off the nearest body's head and let
    // the solver close it. Without this offset every run would just print "no
    // target in fov" whenever the crosshair happens to be nowhere near anyone,
    // which proves nothing about the step law.
    if (!in.ents.empty()) {
        const Entity* near_e = &in.ents[0];
        float best = 1e18f;
        for (const Entity& e : in.ents) {
            const float d = dist_units(cam.eye, e.origin);
            if (d < best) { best = d; near_e = &e; }
        }
        const Vec3 pt = near_e->body_ok ? near_e->head : near_e->origin;
        const Vec3 want = angles_from_dir(pt - cam.eye);
        in.cam.angles = want;
        in.cam.raw_angles = want;
        in.cam.angles.y += 12.f;         // 12 deg of yaw error to work off
        in.cam.raw_angles = in.cam.angles;
        std::printf("  simulated camera -> idx %d head, +12 deg yaw error\n", near_e->index);
    }

    for (int i = 0; i < 10; ++i) {
        const AimResult r = compute_move(in, cfg, 1366.f, 768.f);
        std::printf("  %4d  %7.1f  %4d %4d   %s\n", i, r.fov_dist, r.dx, r.dy, r.hit ? "yes" : "NO");
        if (!r.hit) break;
        // Feed back through the *raw* angles: the game adds mouse counts to the
        // raw angle, and the camera re-derives the corrected one from it.
        in.cam.raw_angles.y -= r.fx * 0.0352f;
        in.cam.raw_angles.x += r.fy * 0.0352f;
        in.cam.angles = in.cam.raw_angles;
        if (r.dx == 0 && r.dy == 0) { std::printf("  settled inside the settle radius\n"); break; }
    }
    return 0;
}

// Every pawn the list offered, and the exact reason it is or is not drawn. This
// is the difference between "the ESP misses that guy" and "that guy is a corpse
// behind a dormant boundary with an unreadable scene node".
//   plate.exe --why
inline int run_why(const Offsets& off) {
    Process proc;
    if (!proc.attach(L"cs2.exe")) { std::printf("why: cs2.exe not running\n"); return 1; }
    Game g(proc, off);
    if (!g.ok()) { std::printf("why: no client.dll\n"); return 1; }

    g.scan_all();

    // What the scan actually saw, before anything is filtered.
    //
    // "0 candidate(s)" has two completely different causes - the entity list is
    // not there (stale dwEntityList, or a build where the chunk table moved) or
    // it is there and every slot was rejected. Printing the chunks settles it in
    // one look instead of another round of guessing.
    {
        const std::uintptr_t list = proc.read<std::uintptr_t>(g.client() + off.dwEntityList);
        const std::uintptr_t lo = g.client();
        const std::uintptr_t hi = lo + g.client_size();
        const int shift = static_cast<int>(off.entChunkShift);
        const int span = static_cast<int>(off.entChunkMask) + 1;
        const std::size_t stride = static_cast<std::size_t>(g.stride_in_use());
        const std::uint32_t detected = g.stride_detected();

        std::uintptr_t ref_vt = 0;
        std::uintptr_t me = 0;
        {
            std::uintptr_t lp = 0;
            int lt = 0;
            if (g.local_player(lp, lt)) { me = lp; ref_vt = proc.read<std::uintptr_t>(lp); }
        }

        std::printf("scan: client 0x%llX  entlist 0x%llX  stride 0x%zX  chunks %d\n",
                    static_cast<unsigned long long>(lo),
                    static_cast<unsigned long long>(list), stride, Game::kChunkCount);
        if (!detected)
            std::printf("      slot pitch NOT detected: our own pawn was not found at any\n"
                        "      candidate pitch, so no chunk below can be trusted\n");
        else if (detected != static_cast<std::uint32_t>(off.entStride))
            std::printf("      slot pitch 0x%X detected (offsets.cfg says 0x%X - the file is stale,\n"
                        "      the detected one is what the scan uses)\n",
                        detected, static_cast<unsigned>(off.entStride));
        else
            std::printf("      slot pitch 0x%X confirmed by finding our own pawn\n", detected);
        std::printf("      our own pawn class (vtable) 0x%llX\n",
                    static_cast<unsigned long long>(ref_vt));
        if (!list) {
            std::printf("      entity list pointer is NULL - dwEntityList is wrong for this build\n");
        } else {
            int used = 0, total = 0, rejected = 0;
            bool found_us = false;
            for (int i = 0; i < Game::kChunkCount; ++i) {
                const std::uintptr_t chunk = proc.read<std::uintptr_t>(
                    list + off.entChunkBase +
                    off.entChunkStride * static_cast<std::uintptr_t>(i));
                if (!chunk) continue;
                const int base = i << shift;
                if (!Game::real_chunk(chunk)) {
                    ++rejected;
                    std::printf("      chunk %2d  %5d..%-5d  ptr 0x%llX  REJECTED as not-heap "
                                "(module or nonsense pointer)\n",
                                i, base, base + span - 1,
                                static_cast<unsigned long long>(chunk));
                    continue;
                }
                std::vector<unsigned char> buf(stride * static_cast<std::size_t>(span));
                if (!proc.read_raw(chunk, buf.data(), buf.size())) {
                    std::printf("      chunk %2d  %5d..%-5d  ptr 0x%llX  read failed\n",
                                i, base, base + span - 1,
                                static_cast<unsigned long long>(chunk));
                    continue;
                }
                int hits = 0, same = 0, us = -1;
                for (int slot = 0; slot < span; ++slot) {
                    std::uintptr_t e = 0;
                    std::memcpy(&e, buf.data() + static_cast<std::size_t>(slot) * stride, sizeof e);
                    if (!e) continue;
                    if (me && e == me) us = base + slot;
                    const std::uintptr_t vt = proc.read<std::uintptr_t>(e);
                    if (vt >= lo && vt < hi) ++hits;
                    if (ref_vt && vt == ref_vt) ++same;
                }
                used += hits ? 1 : 0;
                total += hits;
                if (us >= 0) found_us = true;
                std::printf("      chunk %2d  %5d..%-5d  ptr 0x%llX  %d client-class slot(s), "
                            "%d same class as us%s\n",
                            i, base, base + span - 1,
                            static_cast<unsigned long long>(chunk), hits, same,
                            us >= 0 ? "  <- we are in this chunk" : "");
            }
            std::printf("      %d chunk(s) with entities, %d client-class slot(s), %d rejected\n",
                        used, total, rejected);
            if (me && !found_us)
                std::printf("      OUR OWN PAWN 0x%llX IS NOT IN ANY CHUNK - the table read\n"
                            "      here is not the one holding players. That is the bug.\n",
                            static_cast<unsigned long long>(me));
            if (!used)
                std::printf("      every chunk was empty or unreadable - stride 0x%zX or\n"
                            "      entChunkBase/entChunkStride is wrong for this build\n", stride);
        }
        std::printf("\n");
    }

    std::uintptr_t pawn = 0;
    int team = 0;
    if (!g.local_player(pawn, team)) {
        std::printf("why: no local player resolved - join a round\n");
        return 2;
    }

    std::vector<Game::Drop> drops;
    const auto ents = g.snapshot(team, pawn, /*force=*/true, /*sparse=*/false, &drops,
                                 /*include_team=*/true);

    const auto cands = g.cand_snapshot();
    std::printf("local pawn 0x%llX team %d hp %d   %zu candidate(s), %zu drawn\n\n",
                static_cast<unsigned long long>(pawn), team, g.health_of(pawn),
                cands.size(), ents.size());

    // The question everyone actually asks is "how many should there be". Count
    // the server against itself: live enemies, live teammates, and how many of
    // the candidate slots are the same pawn seen twice.
    {
        int enemy_alive = 0, team_alive = 0, unknown_alive = 0, dead = 0;
        for (const Entity& e : ents) {
            if (!e.team_known) ++unknown_alive;
            else if (e.friendly) ++team_alive;
            else ++enemy_alive;
        }
        for (const Game::Drop& d : drops)
            if (std::strstr(d.why, "dead")) ++dead;
        std::printf("  %zu distinct pawn(s) -> %d enemy alive, %d teammate alive, %d unknown side, %d dead\n",
                    ents.size(), enemy_alive, team_alive, unknown_alive, dead);
        std::printf("  (a full casual holds 10 pawns: 5 enemies, 4 teammates, you)\n\n");
    }

    std::printf("  idx   verdict\n");
    for (const Game::Drop& d : drops)
        std::printf("  %4d  dropped: %s\n", d.index, d.why);

    std::printf("\n  drawn: ");
    for (const Entity& e : ents)
        std::printf("%d(%s hp %d) ", e.index,
                    !e.team_known ? "side?" : (e.friendly ? "TEAM" : "enemy"), e.health);
    std::printf("\n");

    // What the aim solver would get, which is a different list: teammates,
    // unknown side and cached positions are excluded there. Printing it here is
    // the difference between "the ESP sees them" and "the aim can shoot them".
    {
        const auto aimable = g.snapshot(team, pawn, /*force=*/true, /*sparse=*/false,
                                        nullptr, /*include_team=*/false);
        std::printf("  aimable: %zu  ", aimable.size());
        for (const Entity& e : aimable) std::printf("%d ", e.index);
        std::printf("\n");
    }

    // Anything in the list that is neither drawn nor explained is the real bug,
    // so it is called out by index rather than left to be noticed.
    int unexplained = 0;
    for (const auto& c : cands) {
        bool in_drops = false, in_ents = false;
        for (const Game::Drop& d : drops) if (d.index == c.index) { in_drops = true; break; }
        for (const Entity& e : ents) if (e.index == c.index) { in_ents = true; break; }
        if (!in_drops && !in_ents) {
            std::printf("  %4d  UNEXPLAINED - neither drawn nor dropped\n", c.index);
            ++unexplained;
        }
    }
    if (!unexplained) std::printf("\n  every candidate is accounted for\n");
    return 0;
}

// Every entity the list offers, with the reason it was kept or dropped. Answers
// "why does the ESP skip that guy" without a debugger.
inline int run_list(const Offsets& off) {
    Process proc;
    if (!proc.attach(L"cs2.exe")) { std::printf("list: cs2.exe not running\n"); return 1; }
    Game g(proc, off);
    if (!g.ok()) { std::printf("list: no client.dll\n"); return 1; }

    g.scan_all();
    g.dump_candidates();

    std::uintptr_t pawn = 0;
    int team = 0;
    if (g.local_player(pawn, team)) {
        const auto ents = g.snapshot(team, pawn);
        std::printf("\n  local team %d -> %zu enemy pawn(s) pass the filter\n", team, ents.size());
    }
    return 0;
}


