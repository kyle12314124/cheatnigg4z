#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <string>
#include <vector>
#include <windows.h>

// Finds player objects by class name, not by netvar. Every Source 2 entity
// instance points at an identity object at +0x10, and that identity carries the
// designer name string. Scanning the heap for objects whose vtable is in
// client.dll and whose identity names a player class gives the pawn address with
// no offset assumed at all. Health and team are then read at neighbouring
// offsets so a 4-byte slip is visible instead of fatal.
namespace findplayer {

struct Hit {
    std::uint64_t addr = 0;
    char name[64]{};
    int hp344 = -1, hp348 = -1, hp34C = -1;
    int team3E4 = -1, team3E6 = -1, team3E8 = -1;
    std::uint64_t scene = 0;
};

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull && (p & 7ull) == 0ull;
}

// Exact designer names only. Substring matching pulled schema strings and
// player *service* children (CCSPlayer_CameraServices and friends). The pawn and
// the controller have fixed designer names; match those and nothing else.
inline bool anyname(const char* s) {
    for (int i = 0; s[i]; ++i) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        if (!((c >= 0x20 && c < 0x7F))) return false;
    }
    return s[0] != 0;
}

inline bool playerish(const char* s) {
    return std::strcmp(s, "player") == 0 || std::strcmp(s, "cs_player_controller") == 0 ||
           std::strcmp(s, "player_controller") == 0;
}

} // namespace findplayer

inline int run_findplayer(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("findplayer: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) { std::printf("findplayer: no client.dll\n"); return 1; }

    HANDLE h = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, p.pid());
    if (!h) { std::printf("findplayer: cannot open process\n"); return 1; }

    std::vector<findplayer::Hit> hits;
    std::vector<unsigned char> buf(4 * 1024 * 1024);
    std::size_t scanned = 0;

    std::uintptr_t addr = 0x10000;
    for (;;) {
        MEMORY_BASIC_INFORMATION mbi{};
        if (!VirtualQueryEx(h, reinterpret_cast<LPCVOID>(addr), &mbi, sizeof mbi)) break;
        const std::uintptr_t base = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress);
        addr = base + mbi.RegionSize;
        if (addr <= base) break;

        if (mbi.State != MEM_COMMIT) continue;
        if (mbi.Type != MEM_PRIVATE) continue;   // images carry schema strings, not instances
        if (!(mbi.Protect & (PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE))) continue;
        if (mbi.RegionSize > 512ull * 1024 * 1024) continue;

        const std::size_t size = mbi.RegionSize;
        for (std::size_t o = 0; o < size; o += buf.size() - 8192) {
            const std::size_t len = (size - o < buf.size()) ? (size - o) : buf.size();
            SIZE_T got = 0;
            if (!ReadProcessMemory(h, reinterpret_cast<LPCVOID>(base + o), buf.data(), len, &got) ||
                got < 0x200) continue;
            scanned += got;

            for (std::size_t i = 0; i + 0x40 <= got; i += 8) {
                std::uint64_t vt = 0;
                std::memcpy(&vt, &buf[i], 8);
                if (vt < client || vt >= client + imageSize) continue;

                const std::uint64_t ent = base + o + i;
                const std::uint64_t ident = p.read<std::uint64_t>(ent + 0x10);
                if (!findplayer::canonical(ident)) continue;

                findplayer::Hit hit{};
                hit.addr = ent;

                // Name offset inside the identity is not fixed across entity
                // kinds, so every qword in it is tried - but the match is exact,
                // which is what keeps schema strings and player *service*
                // children out.
                alignas(8) unsigned char id[0xA0]{};
                if (!p.read_raw(static_cast<std::uintptr_t>(ident), id, sizeof id)) continue;
                for (std::size_t q = 0; q < 0xA0; q += 8) {
                    std::uint64_t s = 0;
                    std::memcpy(&s, &id[q], 8);
                    if (!findplayer::canonical(s)) continue;
                    char str[64]{};
                    if (!p.read_raw(static_cast<std::uintptr_t>(s), str, 48)) continue;
                    if (!str[0]) continue;
                    if (!findplayer::playerish(str)) continue;
                    std::snprintf(hit.name, sizeof hit.name, "%s", str);
                    break;
                }
                if (!hit.name[0]) continue;

                hit.hp344  = p.read<int>(ent + 0x344, -1);
                hit.hp348  = p.read<int>(ent + 0x348, -1);
                hit.hp34C  = p.read<int>(ent + 0x34C, -1);
                hit.team3E4 = p.read<int>(ent + 0x3E4, -1);
                hit.team3E6 = p.read<int>(ent + 0x3E6, -1);
                hit.team3E8 = p.read<int>(ent + 0x3E8, -1);
                hit.scene = p.read<std::uint64_t>(ent + off.m_pGameSceneNode);

                hits.push_back(hit);
                if (hits.size() >= 256) break;
            }
            if (hits.size() >= 256) break;
        }
        if (hits.size() >= 256) break;
    }
    CloseHandle(h);

    std::printf("findplayer: scanned %zu MB\n", scanned / (1024 * 1024));
    std::printf("            %zu player-class object(s)\n", hits.size());
    std::printf("  address         name                    hp@344 hp@348 hp@34C  team@3E4 @3E6 @3E8  scene\n");
    for (const findplayer::Hit& x : hits) {
        std::printf("  0x%012llX  %-22s %6d %6d %6d   %7d %4d %4d  0x%012llX\n",
                    static_cast<unsigned long long>(x.addr), x.name,
                    x.hp344, x.hp348, x.hp34C, x.team3E4, x.team3E6, x.team3E8,
                    static_cast<unsigned long long>(x.scene));
    }
    return hits.empty() ? 2 : 0;
}

// Tally of designer names across every entity-shaped object in private memory.
// One run answers the naming question outright: what is a player pawn actually
// called in this build.
inline int run_names(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("names: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");

    HANDLE h = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, p.pid());
    if (!h) { std::printf("names: cannot open process\n"); return 1; }

    std::vector<std::string> seen;
    std::vector<int> counts;
    std::vector<unsigned char> buf(4 * 1024 * 1024);

    std::uintptr_t addr = 0x10000;
    for (;;) {
        MEMORY_BASIC_INFORMATION mbi{};
        if (!VirtualQueryEx(h, reinterpret_cast<LPCVOID>(addr), &mbi, sizeof mbi)) break;
        const std::uintptr_t base = reinterpret_cast<std::uintptr_t>(mbi.BaseAddress);
        addr = base + mbi.RegionSize;
        if (addr <= base) break;
        if (mbi.State != MEM_COMMIT) continue;
        if (mbi.Type != MEM_PRIVATE) continue;
        if (!(mbi.Protect & (PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE))) continue;
        if (mbi.RegionSize > 512ull * 1024 * 1024) continue;

        const std::size_t size = mbi.RegionSize;
        for (std::size_t o = 0; o < size; o += buf.size() - 8192) {
            const std::size_t len = (size - o < buf.size()) ? (size - o) : buf.size();
            SIZE_T got = 0;
            if (!ReadProcessMemory(h, reinterpret_cast<LPCVOID>(base + o), buf.data(), len, &got) ||
                got < 0x100) continue;

            for (std::size_t i = 0; i + 0x40 <= got; i += 8) {
                std::uint64_t vt = 0;
                std::memcpy(&vt, &buf[i], 8);
                if (vt < client || vt >= client + imageSize) continue;

                const std::uint64_t ent = base + o + i;
                const std::uint64_t ident = p.read<std::uint64_t>(ent + 0x10);
                if (!findplayer::canonical(ident)) continue;

                alignas(8) unsigned char id[0xA0]{};
                if (!p.read_raw(static_cast<std::uintptr_t>(ident), id, sizeof id)) continue;

                for (std::size_t q = 0; q < 0xA0; q += 8) {
                    std::uint64_t s = 0;
                    std::memcpy(&s, &id[q], 8);
                    if (!findplayer::canonical(s)) continue;
                    char str[48]{};
                    if (!p.read_raw(static_cast<std::uintptr_t>(s), str, 40)) continue;
                    if (!findplayer::anyname(str)) continue;
                    if (std::strlen(str) < 3) continue;

                    bool merged = false;
                    for (std::size_t k = 0; k < seen.size(); ++k) {
                        if (seen[k] == str) { ++counts[k]; merged = true; break; }
                    }
                    if (!merged && seen.size() < 400) { seen.push_back(str); counts.push_back(1); }
                    break;
                }
            }
        }
    }
    CloseHandle(h);

    std::printf("names: %zu distinct designer name(s)\n", seen.size());
    for (std::size_t i = 0; i < seen.size(); ++i)
        std::printf("  %5d  %s\n", counts[i], seen[i].c_str());
    (void)off;
    return 0;
}
