#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "game.hpp"
#include <cstdio>
#include <cmath>
#include <vector>
#include <windows.h>

// Derives offsets from the live client.dll instead of trusting the stamp.
// Every check is structural: does this deref produce a value that makes sense
// as a health / team / origin / view matrix. Requires cs2.exe running.
inline int run_probe(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) {
        std::printf("probe: cs2.exe not running\n");
        return 1;
    }

    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t size = p.module_size(L"client.dll");
    if (!client || !size) {
        std::printf("probe: client.dll not found\n");
        return 1;
    }
    std::printf("probe: client.dll 0x%llX  size 0x%zX\n\n",
                static_cast<unsigned long long>(client), size);

    auto printable = [](float f) { return std::isfinite(f) && std::fabs(f) < 1e7f; };

    // 1. entity list head + first chunk
    const std::uintptr_t list = p.read<std::uintptr_t>(client + off.dwEntityList);
    std::printf("[entity list]   stamp 0x%llX -> 0x%llX\n",
                static_cast<unsigned long long>(off.dwEntityList),
                static_cast<unsigned long long>(list));
    if (list) {
        const std::uintptr_t chunk = p.read<std::uintptr_t>(list + off.entChunkBase);
        std::printf("                chunk0 0x%llX  (base 0x%llX)\n",
                    static_cast<unsigned long long>(chunk),
                    static_cast<unsigned long long>(off.entChunkBase));
        if (chunk) {
            for (int i = 1; i <= 4; ++i) {
                const std::uintptr_t e = p.read<std::uintptr_t>(chunk + off.entStride * i);
                std::printf("                ent[%d] 0x%llX\n", i, static_cast<unsigned long long>(e));
            }
        }
    }

    // 2. local controller
    const std::uintptr_t ctrl = p.read<std::uintptr_t>(client + off.dwLocalPlayerController);
    std::printf("\n[controller]    stamp 0x%llX -> 0x%llX\n",
                static_cast<unsigned long long>(off.dwLocalPlayerController),
                static_cast<unsigned long long>(ctrl));
    if (!ctrl) {
        std::printf("                anchor looks stale - re-dump dwLocalPlayerController\n");
        return 2;
    }

    // 3. pawn handle: scan for a value that resolves to a live pawn
    Game g(p, off);
    struct Cand { std::uint32_t handle_off; std::uint32_t pawn_handle; std::uintptr_t pawn; int health; int team; };
    std::vector<Cand> cands;

    for (std::uint32_t o = 0x300; o < 0x800; o += 4) {
        const std::uint32_t h = p.read<std::uint32_t>(ctrl + o);
        if (!h) continue;
        const std::uint32_t idx = h & 0x7FFF;
        if (idx < 1 || idx > 64) continue;
        const std::uintptr_t pawn = g.entity(static_cast<int>(idx));
        if (!pawn) continue;
        const int hp = p.read<int>(pawn + off.m_iHealth, -1);
        const int team = static_cast<int>(p.read<std::uint8_t>(pawn + off.m_iTeamNum, 0xFF));
        if (hp < 1 || hp > 100) continue;
        if (team != 2 && team != 3) continue;
        cands.push_back({ o, h, pawn, hp, team });
    }

    std::printf("\n[pawn handle]   %zu candidate(s) resolving to a live pawn\n", cands.size());
    for (const Cand& c : cands) {
        std::printf("                m_hPlayerPawn=0x%X  handle=0x%X  pawn=0x%llX  hp=%d team=%d\n",
                    c.handle_off, c.pawn_handle,
                    static_cast<unsigned long long>(c.pawn), c.health, c.team);
    }
    if (cands.empty()) {
        std::printf("                none - entity walk or the controller anchor is wrong\n");
        return 3;
    }

    const std::uintptr_t pawn = cands.front().pawn;

    // 4. scene node: pointer whose deref is a plausible world position
    std::printf("\n[scene node]    scanning 0x280..0x600\n");
    int sn_hits = 0;
    for (std::uint32_t o = 0x280; o < 0x600; o += 8) {
        const std::uintptr_t sn = p.read<std::uintptr_t>(pawn + o);
        if (sn < 0x10000) continue;
        const Vec3 pos = p.read<Vec3>(sn + off.snAbsOrigin);
        if (!printable(pos.x) || !printable(pos.y) || !printable(pos.z)) continue;
        if (std::fabs(pos.x) > 20000.f || std::fabs(pos.y) > 20000.f || std::fabs(pos.z) > 5000.f) continue;
        if (pos.x == 0.f && pos.y == 0.f) continue;
        std::printf("                m_pGameSceneNode=0x%X  origin=(%.0f %.0f %.0f)\n", o, pos.x, pos.y, pos.z);
        if (++sn_hits >= 4) break;
    }
    if (!sn_hits) std::printf("                no candidate\n");

    // 5. view matrix: scan client.dll for a 4x4 whose w-row xyz is unit length
    std::printf("\n[view matrix]   scanning client.dll for unit w-row\n");
    constexpr std::size_t kBlock = 8192;
    std::vector<unsigned char> buf(kBlock + 64);
    int vm_hits = 0;

    for (std::size_t base = 0; base + kBlock < size && vm_hits < 8; base += kBlock - 64) {
        if (!p.read_raw(client + base, buf.data(), kBlock)) continue;
        for (std::size_t i = 0; i + 64 <= kBlock; i += 4) {
            const float* m = reinterpret_cast<const float*>(buf.data() + i);
            const float len = std::sqrt(m[12] * m[12] + m[13] * m[13] + m[14] * m[14]);
            if (!(len > 0.985f && len < 1.015f)) continue;
            if (!printable(m[15]) || std::fabs(m[15]) > 1e6f) continue;
            if (m[0] == 0.f && m[5] == 0.f) continue;
            std::printf("                +0x%zX  fwd=(%.2f %.2f %.2f) w=%.1f m00=%.2f m11=%.2f\n",
                        base + i, m[12], m[13], m[14], m[15], m[0], m[5]);
            if (++vm_hits >= 8) break;
        }
    }
    if (!vm_hits) std::printf("                no candidate - is the game running past the main menu?\n");

    std::printf("\nprobe done. paste this whole output back and the stamp gets corrected.\n");
    return 0;
}
