#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "game.hpp"
#include <cstdio>
#include <cstdint>

// End-to-end check of the configured numbers against the live process. Prints
// each hop so a wrong offset shows up as a wrong value, not a blank screen.
inline int run_check(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("check: cs2.exe not running\n"); return 1; }
    Game g(p, off);
    if (!g.ok()) { std::printf("check: client.dll not mapped\n"); return 1; }

    const std::uintptr_t client = g.client();
    std::printf("check: client.dll 0x%llX\n", static_cast<unsigned long long>(client));

    const std::uintptr_t list = p.read<std::uintptr_t>(client + off.dwEntityList);
    std::printf("  dwEntityList   client+0x%-8llX -> 0x%llX\n",
                static_cast<unsigned long long>(off.dwEntityList),
                static_cast<unsigned long long>(list));

    const std::uintptr_t lp = p.read<std::uintptr_t>(client + off.dwLocalPlayerPawn);
    std::printf("  local pawn     client+0x%-8llX -> 0x%llX\n",
                static_cast<unsigned long long>(off.dwLocalPlayerPawn),
                static_cast<unsigned long long>(lp));

    const std::uintptr_t ctrl = p.read<std::uintptr_t>(client + off.dwLocalPlayerController);
    std::printf("  controller     client+0x%-8llX -> 0x%llX\n",
                static_cast<unsigned long long>(off.dwLocalPlayerController),
                static_cast<unsigned long long>(ctrl));
    if (ctrl) {
        const std::uint32_t handle = p.read<std::uint32_t>(ctrl + off.m_hPlayerPawn);
        const std::uintptr_t viaHandle = g.entity(static_cast<int>(handle & 0x7FFF));
        std::printf("    m_hPlayerPawn(0x%llX) 0x%X -> entity 0x%llX\n",
                    static_cast<unsigned long long>(off.m_hPlayerPawn), handle,
                    static_cast<unsigned long long>(viaHandle));
    }

    if (lp) {
        const std::uintptr_t sn = g.scene_node(lp);
        const Vec3 o = g.origin_of(lp);
        const Vec3 e = g.eye_position(lp);
        const Vec3 a = g.eye_angles(lp);
        std::printf("  hp %d  team %d  life %d  shots %d  spotted %d  dormant %d\n",
                    g.health_of(lp), g.team_of(lp), g.life_of(lp),
                    g.shots_fired(lp), g.spotted(lp) ? 1 : 0, g.dormant(lp) ? 1 : 0);
        std::printf("  scene node     0x%llX\n", static_cast<unsigned long long>(sn));
        std::printf("  origin         %.1f %.1f %.1f\n", o.x, o.y, o.z);
        std::printf("  eye            %.1f %.1f %.1f\n", e.x, e.y, e.z);
        std::printf("  eye angles     %.1f %.1f %.1f\n", a.x, a.y, a.z);
        const std::uintptr_t bones = g.bone_array(lp);
        std::printf("  bone array     0x%llX\n", static_cast<unsigned long long>(bones));
        if (bones) {
            const Vec3 b0 = p.read<Vec3>(bones + off.bonePos);
            const Vec3 b6 = p.read<Vec3>(bones + off.boneStride * 6 + off.bonePos);
            std::printf("    bone0 %.1f %.1f %.1f   bone6(head) %.1f %.1f %.1f\n",
                        b0.x, b0.y, b0.z, b6.x, b6.y, b6.z);
        }
    }

    const Mat4 vm = g.view_matrix();
    Vec2 o{};
    std::uintptr_t pawn = 0;
    int team = 0;
    if (g.local_player(pawn, team)) {
        const Vec3 eye = g.eye_position(pawn);
        std::printf("  local_player() pawn 0x%llX team %d\n",
                    static_cast<unsigned long long>(pawn), team);
        std::printf("  matrix         [%.3f %.3f %.3f %.3f | %.3f %.3f %.3f %.3f | %.4f %.4f %.4f %.4f]\n",
                    vm.m[3][0], vm.m[3][1], vm.m[3][2], vm.m[3][3],
                    vm.m[0][0], vm.m[0][1], vm.m[0][2], vm.m[0][3],
                    vm.m[3][0], vm.m[3][1], vm.m[3][2], vm.m[3][3]);
        if (world_to_screen(vm, eye, o, 1366.f, 768.f))
            std::printf("  eye -> screen  %.1f %.1f   (centre 683 384)\n", o.x, o.y);

        const std::vector<Entity> ents = g.snapshot(team, pawn);
        std::printf("  enemies        %zu\n", ents.size());
        for (const Entity& e : ents)
            std::printf("    idx %2d  0x%llX  hp %3d team %d at %.0f %.0f %.0f\n",
                        e.index, static_cast<unsigned long long>(e.pawn), e.health, e.team,
                        e.origin.x, e.origin.y, e.origin.z);
    } else {
        std::printf("  local_player() FAILED\n");
    }
    return 0;
}
