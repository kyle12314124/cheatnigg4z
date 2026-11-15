#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include <windows.h>

// Anchor discovery with no stamp and no signature: candidate lists and
// candidate controllers are cross-validated against each other. A pair is real
// when the controller's pawn handle resolves through that list to an instance
// whose vtable lives in client.dll's .rdata and whose health/team are sane.
namespace resolve {

inline bool canonical(std::uint64_t p) {
    return p > 0x10000ull && p < 0x00007FFFFFFFFFFFull && (p & 7ull) == 0ull;
}

struct Section {
    std::uint32_t va = 0;
    std::uint32_t size = 0;
    bool isRdata = false;
};

inline std::vector<Section> sections(const Process& p, std::uintptr_t client) {
    std::vector<Section> out;
    const std::uint32_t peOff = p.read<std::uint32_t>(client + 0x3C);
    if (!peOff) return out;
    const std::uint16_t nsec = p.read<std::uint16_t>(client + peOff + 6);
    const std::uint16_t opt = p.read<std::uint16_t>(client + peOff + 20);
    if (!nsec || nsec > 64) return out;

    const std::uintptr_t tab = client + peOff + 24 + opt;
    for (std::uint16_t i = 0; i < nsec; ++i) {
        char name[9]{};
        p.read_raw(tab + i * 40u, name, 8);
        const std::uint32_t vs = p.read<std::uint32_t>(tab + i * 40u + 8);
        const std::uint32_t va = p.read<std::uint32_t>(tab + i * 40u + 12);
        if (vs) out.push_back({ va, vs, std::strcmp(name, ".rdata") == 0 });
    }
    return out;
}

inline bool in_module(const std::vector<Section>& secs, std::uintptr_t client, std::uint64_t ptr) {
    for (const Section& s : secs)
        if (ptr >= client + s.va && ptr < client + s.va + s.size) return s.isRdata;
    return false;
}

// Static pointers live in the writable data sections.
inline bool in_data(const std::vector<Section>& secs, std::uintptr_t client, std::uintptr_t addr) {
    for (const Section& s : secs) {
        if (s.va < 0x100000) continue;
        if (addr >= client + s.va && addr < client + s.va + s.size) return true;
    }
    return false;
}

} // namespace resolve

inline int run_resolve(const Offsets& off) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("resolve: cs2.exe not running\n"); return 1; }

    const std::uintptr_t client = p.module(L"client.dll");
    if (!client) { std::printf("resolve: client.dll not mapped\n"); return 1; }

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    if (secs.empty()) { std::printf("resolve: no section table\n"); return 1; }
    std::printf("resolve: client.dll 0x%llX\n", static_cast<unsigned long long>(client));

    // ---- collect candidates from every writable data section ----
    std::vector<std::pair<std::uintptr_t,int>> lists;
    std::vector<std::uintptr_t> ctrls;    // pointers to controller-ish objects
    std::vector<std::uint8_t> buf(4 * 1024 * 1024);

    for (const resolve::Section& s : secs) {
        if (s.va < 0x100000) continue;
        for (std::uint32_t base = 0; base < s.size; base += static_cast<std::uint32_t>(buf.size()) - 4096) {
            const std::size_t len = std::min<std::size_t>(buf.size(), s.size - base);
            if (!p.read_raw(client + s.va + base, buf.data(), len)) continue;

            for (std::size_t i = 0; i + 8 <= len; i += 8) {
                const std::uint64_t v = *reinterpret_cast<const std::uint64_t*>(&buf[i]);
                if (!resolve::canonical(v)) continue;
                uint64_t vt = p.read<std::uint64_t>(v);
                if (!resolve::in_module(secs, client, vt)) continue;

                // entity system: list+0x10 -> chunk, chunk holds instance ptrs
                const std::uint64_t chunk = p.read<std::uint64_t>(v + 0x10);
                if (resolve::canonical(chunk)) {
                    int dense = 0;
                    for (int idx = 0; idx < 64; ++idx) {
                        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * idx);
                        if (!resolve::canonical(ent)) continue;
                        if (resolve::in_module(secs, client, p.read<std::uint64_t>(ent))) ++dense;
                    }
                    if (dense >= 8) lists.push_back({ client + s.va + base + i, dense });
                }

                // controller: m_hPlayerPawn reads as a plausible handle
                // CS2 pawn handles index well past 64 - controllers sit low,
                // pawns do not. Cap at the handle field width, not 64.
                const std::uint32_t handle = p.read<std::uint32_t>(v + off.m_hPlayerPawn);
                const std::uint32_t idx = handle & 0x7FFF;
                if (handle && idx >= 1 && idx <= 0x3FFF) ctrls.push_back(client + s.va + base + i);
            }
        }
    }

    std::printf("[candidates]    %zu list(s), %zu controller(s)\n", lists.size(), ctrls.size());
    std::sort(lists.begin(), lists.end(), [](const auto& a, const auto& b) { return a.second > b.second; });
    for (std::size_t i = 0; i < lists.size() && i < 6; ++i)
        std::printf("  list cand client+0x%llX  dense %d  -> 0x%llX\n",
                    (unsigned long long)(lists[i].first - client), lists[i].second,
                    (unsigned long long)p.read<std::uint64_t>(lists[i].first));
    if (ctrls.empty()) {
        std::printf("\n  no local controller in memory - you are in a menu, not a server.\n");
        return 2;
    }

    // ---- cross-validate: list + controller that actually points at a live pawn ----
    struct Pair { std::uintptr_t listField, ctlField; std::uint64_t pawn; int hp, team; Vec3 org; };
    std::vector<Pair> pairs;

    for (const auto& lfe : lists) {
        const std::uintptr_t lf = lfe.first;
        const std::uint64_t list = p.read<std::uint64_t>(lf);
        if (!resolve::canonical(list)) continue;

        for (std::uintptr_t cf : ctrls) {
            const std::uint64_t ctl = p.read<std::uint64_t>(cf);
            if (!resolve::canonical(ctl)) continue;

            const std::uint32_t handle = p.read<std::uint32_t>(ctl + off.m_hPlayerPawn);
            const int idx = handle & 0x7FFF;
            if (idx < 1 || idx > 0x3FFF) continue;

            const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
            if (!resolve::canonical(chunk)) continue;
            const std::uint64_t pawn = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
            if (!resolve::canonical(pawn)) continue;
            if (!resolve::in_module(secs, client, p.read<std::uint64_t>(pawn))) continue;

            const int hp = p.read<int>(pawn + off.m_iHealth, -1);
            const int team = p.read<int>(pawn + off.m_iTeamNum, -1);
            if (hp < 1 || hp > 100) continue;
            if (team != 2 && team != 3) continue;

            const std::uint64_t sn = p.read<std::uint64_t>(pawn + off.m_pGameSceneNode);
            Vec3 org{};
            if (resolve::canonical(sn)) org = p.read<Vec3>(sn + off.snAbsOrigin);
            if (org.x == 0.f && org.y == 0.f) continue;

            pairs.push_back({ lf, cf, pawn, hp, team, org });
        }
    }

    std::printf("[validated]     %zu pair(s)\n", pairs.size());
    for (std::size_t i = 0; i < pairs.size() && i < 8; ++i) {
        const Pair& v = pairs[i];
        std::printf("  list client+0x%llX | ctl client+0x%llX | pawn 0x%llX hp %d team %d at (%.0f %.0f %.0f)\n",
                    static_cast<unsigned long long>(v.listField - client),
                    static_cast<unsigned long long>(v.ctlField - client),
                    static_cast<unsigned long long>(v.pawn), v.hp, v.team, v.org.x, v.org.y, v.org.z);
    }
    if (pairs.empty()) {
        std::printf("  no pair validated - controller exists but no pawn resolved\n");
        return 3;
    }

    // ---- view matrix: unit w-row that projects the local eye to screen centre ----
    const Pair& best = pairs.front();
    const std::uint64_t sn = p.read<std::uint64_t>(best.pawn + off.m_pGameSceneNode);
    Vec3 eye = best.org;
    if (resolve::canonical(sn)) eye = eye + p.read<Vec3>(best.pawn + off.m_vecViewOffset, { 0.f, 0.f, 64.f });

    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);
    std::printf("\n[view matrix]   eye (%.0f %.0f %.0f) screen %dx%d\n", eye.x, eye.y, eye.z, sw, sh);

    std::vector<std::uintptr_t> vm;
    for (const resolve::Section& s : secs) {
        if (s.va < 0x100000) continue;
        for (std::uint32_t base = 0; base < s.size; base += static_cast<std::uint32_t>(buf.size()) - 4096) {
            const std::size_t len = std::min<std::size_t>(buf.size(), s.size - base);
            if (!p.read_raw(client + s.va + base, buf.data(), len)) continue;

            for (std::size_t i = 0; i + 64 <= len; i += 4) {
                const float* m = reinterpret_cast<const float*>(&buf[i]);
                const float l3 = std::sqrt(m[12] * m[12] + m[13] * m[13] + m[14] * m[14]);
                if (!(l3 > 0.985f && l3 < 1.015f)) continue;

                Mat4 mat{};
                std::memcpy(&mat, m, sizeof mat);
                Vec2 out{};
                if (!world_to_screen(mat, eye, out, static_cast<float>(sw), static_cast<float>(sh))) continue;
                if (std::fabs(out.x - sw * 0.5f) > sw * 0.30f) continue;
                if (std::fabs(out.y - sh * 0.5f) > sh * 0.30f) continue;
                vm.push_back(client + s.va + base + i);
            }
        }
    }

    std::printf("                %zu candidate(s)\n", vm.size());
    for (std::size_t i = 0; i < vm.size() && i < 4; ++i)
        std::printf("                client+0x%llX\n", static_cast<unsigned long long>(vm[i] - client));

    std::printf("\n--- offsets.cfg ---\n");
    std::printf("dwEntityList %llX\n", static_cast<unsigned long long>(best.listField - client));
    std::printf("dwLocalPlayerController %llX\n", static_cast<unsigned long long>(best.ctlField - client));
    if (!vm.empty()) std::printf("dwViewMatrix %llX\n", static_cast<unsigned long long>(vm.front() - client));
    return 0;
}

inline int run_entdump(const Offsets& off, std::uintptr_t listOff) {
    Process p;
    if (!p.attach(L"cs2.exe")) { std::printf("entdump: cs2.exe not running\n"); return 1; }
    const std::uintptr_t client = p.module(L"client.dll");
    if (!client) return 1;
    const std::vector<resolve::Section> secs = resolve::sections(p, client);

    const std::uint64_t list = p.read<std::uint64_t>(client + listOff);
    if (!resolve::canonical(list)) { std::printf("entdump: null list\n"); return 1; }

    std::printf("entdump: list 0x%llX\n  idx  vt+off      hp    team  life   sceneNode        origin\n",
                static_cast<unsigned long long>(list));
    for (int idx = 0; idx < 200; ++idx) {
        const std::uint64_t chunk = p.read<std::uint64_t>(list + 0x10 + 8ull * (idx >> 9));
        if (!resolve::canonical(chunk)) continue;
        const std::uint64_t ent = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!resolve::canonical(ent)) continue;
        if (!resolve::in_module(secs, client, p.read<std::uint64_t>(ent))) continue;

        const int hp = p.read<int>(ent + off.m_iHealth, -1);
        const int team = p.read<int>(ent + off.m_iTeamNum, -1);
        const int life = p.read<int>(ent + off.m_lifeState, -1);
        const std::uint64_t sn = p.read<std::uint64_t>(ent + off.m_pGameSceneNode);
        Vec3 org{};
        if (resolve::canonical(sn)) org = p.read<Vec3>(sn + off.snAbsOrigin);
        std::printf("  %3d  0x%08llX  %4d  %3d  %4d   0x%012llX  %8.1f %8.1f %8.1f\n",
                    idx, static_cast<unsigned long long>(p.read<std::uint64_t>(ent) - client),
                    hp, team, life, static_cast<unsigned long long>(sn), org.x, org.y, org.z);
    }
    return 0;
}
