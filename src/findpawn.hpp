#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include <windows.h>

// Finds a live pawn by shape, not by pointer chain: a committed private page
// holding an object with health 1..100, team 2/3, and a scene-node pointer whose
// origin lands inside the map. Proves the netvars and hands back a real object
// to link the static anchors against.
namespace findpawn {

struct Hit {
    std::uint64_t addr = 0;
    int hp = 0;
    int team = 0;
    Vec3 org{};
};

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull && (p & 7ull) == 0ull;
}

} // namespace findpawn

inline int run_findpawn(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("findpawn: cs2.exe not running\n"); return 1; }

    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");

    HANDLE h = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, p.pid());
    if (!h) { std::printf("findpawn: cannot open process\n"); return 1; }

    std::vector<findpawn::Hit> hits;
    std::vector<unsigned char> buf(4 * 1024 * 1024);
    std::size_t scanned = 0;

    const std::uintptr_t hpOff = off.m_iHealth;
    const std::uintptr_t teamOff = off.m_iTeamNum;
    const std::uintptr_t snOff = off.m_pGameSceneNode;

    std::uintptr_t addr = 0x10000;
    bool done = false;
    while (!done) {
        MEMORY_BASIC_INFORMATION mbi{};
        if (!VirtualQueryEx(h, reinterpret_cast<LPCVOID>(addr), &mbi, sizeof mbi)) break;
        const std::uintptr_t base = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress);
        addr = base + mbi.RegionSize;
        if (addr <= base) break;

        if (mbi.State != MEM_COMMIT) continue;
        if (!(mbi.Protect & (PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE))) continue;
        if (mbi.RegionSize > 512ull * 1024 * 1024) continue;

        const std::size_t size = mbi.RegionSize;
        for (std::size_t off2 = 0; off2 < size && !done; off2 += buf.size() - 8192) {
            const std::size_t len = (size - off2 < buf.size()) ? (size - off2) : buf.size();
            SIZE_T got = 0;
            if (!ReadProcessMemory(h, reinterpret_cast<LPCVOID>(base + off2), buf.data(), len, &got) || got < 0x800) continue;
            scanned += got;

            for (std::size_t i = 0; i + 0x800 <= got; i += 8) {
                std::uint64_t vt = 0;
                std::memcpy(&vt, &buf[i], sizeof vt);
                if (vt < client || vt >= client + imageSize) continue;

                int hp = 0;
                std::memcpy(&hp, &buf[i + hpOff], sizeof hp);
                if (hp < 2 || hp > 100) continue;

                int team = 0;
                std::memcpy(&team, &buf[i + teamOff], sizeof team);
                if (team != 2 && team != 3) continue;

                std::uint64_t sn = 0;
                std::memcpy(&sn, &buf[i + snOff], sizeof sn);
                if (!findpawn::canonical(sn)) continue;
                if (sn >= client && sn < client + imageSize) continue;

                Vec3 org{};
                bool gotOrg = false;
                for (std::uint64_t cand : { 0xC4ull, 0xDCull, 0xD0ull, 0xB8ull }) {
                    Vec3 t{};
                    if (!p.read_raw(static_cast<std::uintptr_t>(sn + cand), &t, sizeof t)) continue;
                    if (!(t.x == t.x) || !(t.y == t.y) || !(t.z == t.z)) continue;
                    if (std::fabs(t.x) > 20000.f || std::fabs(t.y) > 20000.f) continue;
                    if (std::fabs(t.z) > 5000.f) continue;
                    if (std::sqrt(t.x * t.x + t.y * t.y) < 100.f) continue;
                    org = t;
                    gotOrg = true;
                    break;
                }
                if (!gotOrg) continue;

                hits.push_back({ base + off2 + i, hp, team, org });
                if (hits.size() >= 64) { done = true; break; }
            }
        }
    }
    CloseHandle(h);

    std::printf("findpawn: scanned %zu MB private RW\n", scanned / (1024 * 1024));
    std::printf("          %zu pawn-shaped object(s)\n", hits.size());
    for (const findpawn::Hit& x : hits) {
        std::printf("  0x%llX  hp %3d  team %d  at (%.0f %.0f %.0f)\n",
                    static_cast<unsigned long long>(x.addr), x.hp, x.team, x.org.x, x.org.y, x.org.z);
    }
    return hits.empty() ? 2 : 0;
}
