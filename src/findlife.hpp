#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include <windows.h>

// Ground truth scan for the local player, with zero offset trust.
//
// The screenshot says the player is at 100 health, alive, on a live map. So an
// object exists whose health int reads 100, whose life-state reads 0, and whose
// team reads 2 or 3. Every neighbouring candidate offset is tried, so a 4-byte
// schema slip cannot hide the object. Nothing is filtered by class, vtable, or
// name - the values are the filter.
namespace findlife {

struct Hit {
    std::uint64_t addr = 0;
    int hpOff = 0, teamOff = 0, lifeOff = 0, hp = 0, team = 0;
    std::uint64_t vt = 0;
};

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull;
}

} // namespace findlife

inline int run_findlife(const Offsets& off, int wantHp, int wantTeam) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("findlife: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");

    HANDLE h = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, p.pid());
    if (!h) { std::printf("findlife: cannot open process\n"); return 1; }

    const int hpOffs[]   = { 0x344, 0x348, 0x34C };
    const int teamOffs[] = { 0x3E4, 0x3E6, 0x3E8 };
    const int lifeOffs[] = { 0x34C, 0x350, 0x354 };
    const int need = 0x360;

    std::vector<findlife::Hit> hits;
    std::vector<unsigned char> buf(4 * 1024 * 1024);
    std::size_t scanned = 0;
    int slotsSeen = 0;

    std::uintptr_t addr = 0x10000;
    for (;;) {
        MEMORY_BASIC_INFORMATION mbi{};
        if (!VirtualQueryEx(h, reinterpret_cast<LPCVOID>(addr), &mbi, sizeof mbi)) break;
        const std::uintptr_t base = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress);
        addr = base + mbi.RegionSize;
        if (addr <= base) break;

        if (mbi.State != MEM_COMMIT) continue;
        if (!(mbi.Protect & (PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE))) continue;
        if (mbi.RegionSize > 512ull * 1024 * 1024) continue;

        const std::size_t size = mbi.RegionSize;
        for (std::size_t o = 0; o < size; o += buf.size() - 8192) {
            const std::size_t len = (size - o < buf.size()) ? (size - o) : buf.size();
            SIZE_T got = 0;
            if (!ReadProcessMemory(h, reinterpret_cast<LPCVOID>(base + o), buf.data(), len, &got) ||
                got < static_cast<SIZE_T>(need)) continue;
            scanned += got;

            for (std::size_t i = 0; i + need <= got; i += 8) {
                std::uint64_t vt = 0;
                std::memcpy(&vt, &buf[i], 8);
                if (!findlife::canonical(vt)) continue;
                ++slotsSeen;

                for (int ho : hpOffs) {
                    int hp = 0;
                    std::memcpy(&hp, &buf[i + ho], 4);
                    if (hp != wantHp) continue;

                    for (int to : teamOffs) {
                        int team = 0;
                        std::memcpy(&team, &buf[i + to], 4);
                        if (team != wantTeam) continue;

                        for (int lo : lifeOffs) {
                            int life = 0;
                            std::memcpy(&life, &buf[i + lo], 4);
                            if (life != 0) continue;

                            findlife::Hit hit{};
                            hit.addr = base + o + i;
                            hit.hpOff = ho;
                            hit.teamOff = to;
                            hit.lifeOff = lo;
                            hit.hp = hp;
                            hit.team = team;
                            hit.vt = vt;
                            hits.push_back(hit);
                            if (hits.size() >= 400) break;
                        }
                        if (hits.size() >= 400) break;
                    }
                    if (hits.size() >= 400) break;
                }
                if (hits.size() >= 400) break;
            }
            if (hits.size() >= 400) break;
        }
        if (hits.size() >= 400) break;
    }
    CloseHandle(h);

    std::printf("findlife: scanned %zu MB, %d vtable-shaped slot(s)\n",
                scanned / (1024 * 1024), slotsSeen);
    std::printf("          target hp=%d team=%d life=0\n", wantHp, wantTeam);
    std::printf("          %zu hit(s)\n", hits.size());
    std::printf("  address         vt(client+rva)   hp@   team@  life@  scene(0x%llX)\n",
                static_cast<unsigned long long>(off.m_pGameSceneNode));
    for (const findlife::Hit& x : hits) {
        const std::uint64_t vtRva = (client && x.vt >= client && x.vt < client + imageSize)
                                        ? x.vt - client : 0;
        const std::uint64_t sn = p.read<std::uint64_t>(x.addr + off.m_pGameSceneNode);
        std::printf("  0x%012llX  0x%08llX       0x%03X  0x%03X  0x%03X   0x%012llX\n",
                    static_cast<unsigned long long>(x.addr),
                    static_cast<unsigned long long>(vtRva),
                    x.hpOff, x.teamOff, x.lifeOff,
                    static_cast<unsigned long long>(sn));
    }
    return hits.empty() ? 2 : 0;
}
