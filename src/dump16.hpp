#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "watch.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <windows.h>

// Entity walk with a configurable chunk-array stride. Two layouts appear in this
// build: an 8-byte chunk pointer array and a 16-byte one. Walking both and
// reporting which produces coherent instances settles it with evidence.
inline int run_dump16(const Offsets& off, std::uintptr_t listOff, int chunkStride, int limit) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("dump: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("dump: no client.dll\n"); return 1; }

    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!watch::canonical(list)) { std::printf("dump: list null\n"); return 1; }

    std::printf("dump: list 0x%llX  slot client+0x%llX  chunkStride %d\n",
                static_cast<unsigned long long>(list),
                static_cast<unsigned long long>(listOff), chunkStride);

    int shown = 0, entities = 0, players = 0;
    std::printf("  idx  entity         vtable+off   hp   team life  scene          origin              name\n");

    for (int idx = 0; idx < 16384 && shown < limit; ++idx) {
        const std::uint64_t chunk = p.read<std::uint64_t>(
            list + 0x10 + static_cast<std::uint64_t>(chunkStride) * (idx >> 9));
        if (!watch::canonical(chunk)) continue;
        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!watch::canonical(ent)) continue;
        const std::uint64_t vt = p.read<std::uint64_t>(ent);
        if (vt < client || vt >= client + imageSize) continue;
        ++entities;

        const int hp = p.read<int>(ent + off.m_iHealth, -1);
        const int team = p.read<int>(ent + off.m_iTeamNum, -1);
        const int life = p.read<int>(ent + off.m_lifeState, -1);
        const std::uint64_t sn = p.read<std::uint64_t>(ent + off.m_pGameSceneNode);
        Vec3 org{};
        if (watch::canonical(sn)) org = p.read<Vec3>(sn + off.snAbsOrigin);

        char nm[64]{};
        watch::name_of(p, ent, nm, sizeof nm);

        const bool player = hp >= 1 && hp <= 100 && (team == 2 || team == 3);
        if (player) ++players;
        if (!player && !nm[0]) continue;
        ++shown;
        std::printf("  %5d  0x%012llX  0x%08llX  %3d  %3d  %4d  0x%012llX  %6.0f %6.0f %6.0f  %s%s\n",
                    idx, static_cast<unsigned long long>(ent),
                    static_cast<unsigned long long>(vt - client), hp, team, life,
                    static_cast<unsigned long long>(sn), org.x, org.y, org.z, nm,
                    player ? "  <- player-shaped" : "");
    }
    std::printf("dump: %d entity instance(s), %d player-shaped\n", entities, players);
    return 0;
}
