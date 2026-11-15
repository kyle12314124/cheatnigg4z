#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "game.hpp"
#include "math.hpp"
#include <windows.h>
#include <cstdio>
#include <vector>

// Live offset audit. Run it with CS2 sitting in a match that has bots or live
// players on the other team; everything below is checked against the running
// process, not against the dump it came from.
inline int run_verify(const Offsets& off, const char* cfg_path) {    std::printf("plate verify - reading %s against the live process\n\n", cfg_path);

    Process proc;
    if (!proc.attach(L"cs2.exe")) {
        std::printf("  cs2.exe not running - start it, get into a match, run again\n");
        return 2;
    }

    int fails = 0;
    auto check = [&](bool ok, const char* name, const char* detail) {
        std::printf("  [%s] %-34s %s\n", ok ? "PASS" : "FAIL", name, detail ? detail : "");
        if (!ok) ++fails;
    };

    char buf[192];
    const std::uintptr_t client = proc.module(L"client.dll");
    std::snprintf(buf, sizeof buf, "base 0x%llX pid %lu",
                  static_cast<unsigned long long>(client), proc.pid());
    check(client != 0, "client.dll", buf);
    if (!client) return 1;

    Game g(proc, off);
    check(g.ok(), "game", "");

    const std::uintptr_t list = proc.read<std::uintptr_t>(client + off.dwEntityList);
    std::snprintf(buf, sizeof buf, "0x%llX", static_cast<unsigned long long>(list));
    check(list != 0, "dwEntityList", buf);

    // ---- entity walk ----
    int pawns = 0;
    std::printf("\n  idx  pawn                  hp  team life\n");
    for (int i = 1; i <= 2048; ++i) {
        const std::uintptr_t e = g.entity(i);
        if (!e) continue;
        const int hp = g.health_of(e);
        const int tm = g.team_of(e);
        if (hp < 0 || hp > 100 || (tm != 2 && tm != 3)) continue;
        ++pawns;
        std::printf("  %3d  0x%014llX  %3d    %d    %d\n", i,
                    static_cast<unsigned long long>(e), hp, tm, g.life_of(e));
    }
    std::snprintf(buf, sizeof buf, "%d pawn(s) with sane hp+team", pawns);
    check(pawns > 0, "entity walk", buf);
    if (pawns == 0) {
        std::printf("         -> either not spawned yet, or the walk/netvars are stale.\n");
        std::printf("            get into a bot match and alive, then: plate.exe --watch\n");
    }

    // ---- local player, each strategy named separately ----
    std::printf("\n  local player\n");
    bool have_local = false;
    std::uintptr_t local_pawn = 0;
    int local_team = 0;

    if (off.localPawn) {
        const int t = g.team_of(off.localPawn);
        std::snprintf(buf, sizeof buf, "0x%llX team %d hp %d",
                      static_cast<unsigned long long>(off.localPawn), t, g.health_of(off.localPawn));
        check(t == 2 || t == 3, "offsets.cfg localPawn", buf);
    } else {
        std::printf("  [ -- ] localPawn not set in cfg (--calibrate writes it)\n");
    }

    const std::uintptr_t direct = proc.read<std::uintptr_t>(client + off.dwLocalPlayerPawn);
    {
        const int t = g.team_of(direct);
        std::snprintf(buf, sizeof buf, "0x%llX team %d", static_cast<unsigned long long>(direct), t);
        const bool ok = direct != 0 && (t == 2 || t == 3);
        check(ok, "dwLocalPlayerPawn slot", buf);
        if (ok) { have_local = true; local_pawn = direct; local_team = t; }
    }

    if (!have_local) {
        const std::uintptr_t ctrl = proc.read<std::uintptr_t>(client + off.dwLocalPlayerController);
        const std::uint32_t handle = ctrl ? proc.read<std::uint32_t>(ctrl + off.m_hPlayerPawn) : 0;
        const std::uintptr_t via_handle = handle ? g.entity(static_cast<int>(handle & 0x7FFF)) : 0;
        const int t = g.team_of(via_handle);
        std::snprintf(buf, sizeof buf, "0x%llX team %d", static_cast<unsigned long long>(via_handle), t);
        const bool ok = via_handle != 0 && (t == 2 || t == 3);
        check(ok, "controller -> m_hPlayerPawn", buf);
        if (ok) { have_local = true; local_pawn = via_handle; local_team = t; }
    }

    if (!have_local) {
        std::printf("\n  no local player - dead, in the menu, or spectating.\n");
        std::printf("  the entity walk above still proves dwEntityList + the netvars.\n");
        std::printf("\n  %s (%d failed)\n", fails == 0 ? "OK - partial" : "PROBLEMS", fails);
        return fails;
    }

    // ---- view matrix ----
    const Mat4 vm = g.view_matrix();
    const Vec3 eye = g.eye_position(local_pawn);
    const Vec3 angles = g.eye_angles(local_pawn);
    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);

    std::snprintf(buf, sizeof buf, "%.0f %.0f %.0f", eye.x, eye.y, eye.z);
    check(Game::plausible(eye), "eye position", buf);

    std::snprintf(buf, sizeof buf, "pitch %.0f yaw %.0f", angles.x, angles.y);
    const bool angles_ok = std::fabs(angles.x) <= 90.f && std::fabs(angles.y) <= 180.f &&
                           !(angles.x == 0.f && angles.y == 0.f);
    check(angles_ok, "m_angEyeAngles", buf);

    // The projection that actually draws: from the pawn's own eye angles, no
    // view matrix involved. If this passes, the overlay can draw.
    {
        const float pr = angles.x * kDeg2Rad;
        const float yr = angles.y * kDeg2Rad;
        const Vec3 fwd{ std::cos(pr) * std::cos(yr), std::cos(pr) * std::sin(yr), -std::sin(pr) };
        Vec2 centre{};
        const bool ok = project_euler(eye, angles, eye + fwd * 500.f, centre,
                                      static_cast<float>(sw), static_cast<float>(sh));
        std::snprintf(buf, sizeof buf, "%.0f,%.0f of %dx%d", centre.x, centre.y, sw, sh);
        check(ok && std::fabs(centre.x - sw * 0.5f) < 2.f && std::fabs(centre.y - sh * 0.5f) < 2.f,
              "projection from eye angles", buf);
    }

    // The matrix is a bonus: used when it validates, ignored when it does not.
    {
        const bool vm_ok = matrix_validates(vm, eye, angles,
                                            static_cast<float>(sw), static_cast<float>(sh));
        std::snprintf(buf, sizeof buf, "%s", vm_ok ? "matrix validates - using it"
                                                   : "stale/unreadable - using eye angles");
        std::printf("  [%s] %-34s %s\n", vm_ok ? "PASS" : "INFO", "dwViewMatrix", buf);
    }

    // ---- skeleton ----
    std::printf("\n  skeleton resolution\n");
    g.scan_all();
    const std::vector<Entity> ents = g.snapshot(local_team, local_pawn);
    std::snprintf(buf, sizeof buf, "%zu enemy pawn(s)", ents.size());
    check(!ents.empty(), "snapshot", buf);

    int with_bones = 0;
    BoneProbe winner;
    const std::size_t shown = ents.size() < 3 ? ents.size() : std::size_t{ 3 };
    for (std::size_t i = 0; i < shown; ++i) {
        const BoneProbe bp = g.resolve_bones(ents[i].pawn, true);
        if (bp && ents[i].bone_ok[kHead]) { ++with_bones; if (!winner) winner = bp; }
    }
    std::snprintf(buf, sizeof buf, "%d of %zu resolved", with_bones, shown);
    check(with_bones > 0, "skeleton bones", buf);

    if (winner) {
        std::printf("\n  winning skeleton: scene node + 0x%llX, stride 0x%llX, pos 0x%llX, score %d\n",
                    static_cast<unsigned long long>(winner.node_off),
                    static_cast<unsigned long long>(winner.stride),
                    static_cast<unsigned long long>(winner.pos), winner.score);
        std::printf("  to pin it (optional - the runtime probe finds it anyway):\n");
        std::printf("    snBoneArray %llX\n", static_cast<unsigned long long>(winner.node_off));
        std::printf("    boneStride  %llX\n", static_cast<unsigned long long>(winner.stride));
        std::printf("    bonePos     %llX\n", static_cast<unsigned long long>(winner.pos));
    }

    std::printf("\n  %s (%d failed)\n", fails == 0 ? "OK - offsets are live" : "PROBLEMS", fails);
    return fails;
}
