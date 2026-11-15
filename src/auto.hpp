#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include "resolve.hpp"
#include "watch.hpp"
#include <algorithm>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include <vector>
#include <windows.h>

// Runtime calibration. Fills the volatile parts of Offsets from the live process
// so nothing has to be stamped, re-stamped, or guessed after a game update.
//
// Two things are found, both by self-consistency rather than by trust:
//
//   view matrix - a float[16] in code-referenced data that is (a) finite and
//   matrix-shaped, (b) changing between frames, and (c) whose inverse camera
//   position projects back to screen centre through itself.
//
//   entity system + netvars - the world whose chunk array yields the most
//   instances carrying a client.dll vtable whose scene-node origin lands inside
//   map bounds, then the health and team offsets that make the majority of those
//   instances read as a live player.
namespace calib {

inline bool finite16(const Mat4& m) {
    for (int r = 0; r < 4; ++r)
        for (int c = 0; c < 4; ++c) {
            const float v = m.m[r][c];
            if (!(v == v) || v > 1e7f || v < -1e7f) return false;
        }
    return true;
}

inline float rowNorm(const Mat4& m, int r) {
    return std::sqrt(m.m[r][0] * m.m[r][0] + m.m[r][1] * m.m[r][1] + m.m[r][2] * m.m[r][2]);
}

// Camera position from a world->view matrix: rows 0..2 are the orthonormal
// basis, column 3 is the translation, so eye = -R^T * t.
inline Vec3 eye_from(const Mat4& m) {
    const float t0 = m.m[0][3], t1 = m.m[1][3], t2 = m.m[2][3];
    return {
        -(m.m[0][0] * t0 + m.m[1][0] * t1 + m.m[2][0] * t2),
        -(m.m[0][1] * t0 + m.m[1][1] * t1 + m.m[2][1] * t2),
        -(m.m[0][2] * t0 + m.m[1][2] * t1 + m.m[2][2] * t2),
    };
}

inline bool same(const Mat4& a, const Mat4& b) {
    for (int r = 0; r < 4; ++r)
        for (int c = 0; c < 4; ++c)
            if (std::fabs(a.m[r][c] - b.m[r][c]) > 1e-7f) return false;
    return true;
}

struct World {
    std::uintptr_t slot = 0;
    int chunkStride = 8;
    int score = 0;
    int hpOff = 0x348;
    int teamOff = 0x3E6;
    int lifeOff = 0x350;
    int snOff = 0x328;
};

} // namespace calib

inline bool autocalibrate(Process& p, Offsets& off, bool verbose) {
    const std::uintptr_t client = p.module(L"client.dll");
    const std::size_t imageSize = p.module_size(L"client.dll");
    if (!client) return false;

    const std::vector<resolve::Section> secs = resolve::sections(p, client);
    if (secs.empty()) return false;

    const std::vector<std::uintptr_t> slots = watch::collect_slots(p, client, secs);
    if (verbose) std::printf("calib: %zu code-referenced slot(s)\n", slots.size());

    const int sw = GetSystemMetrics(SM_CXSCREEN);
    const int sh = GetSystemMetrics(SM_CYSCREEN);
    const float cx = sw * 0.5f, cy = sh * 0.5f;

    // ---- view matrix: live, matrix-shaped, self-consistent ----
    struct Cand { std::uintptr_t slot; Mat4 m; };
    std::vector<Cand> cands;
    for (std::uintptr_t s : slots) {
        Mat4 m{};
        if (!p.read_raw(s, &m, sizeof m)) continue;
        if (!calib::finite16(m)) continue;
        const float n0 = calib::rowNorm(m, 0), n1 = calib::rowNorm(m, 1), n2 = calib::rowNorm(m, 2);
        if (!(n0 > 0.5f && n0 < 2.f)) continue;
        if (!(n1 > 0.5f && n1 < 2.f)) continue;
        if (!(n2 > 0.5f && n2 < 2.f)) continue;
        if (!(std::fabs(m.m[3][3]) > 1e-4f && std::fabs(m.m[3][3]) < 8.f)) continue;
        cands.push_back({ s, m });
    }

    Sleep(120);

    std::uintptr_t vmSlot = 0;
    Vec3 eye{};
    float bestErr = 1e9f;
    for (const Cand& c : cands) {
        Mat4 now{};
        if (!p.read_raw(c.slot, &now, sizeof now)) continue;
        if (calib::same(c.m, now)) continue;          // static data, not the camera
        if (!calib::finite16(now)) continue;

        const Vec3 e = calib::eye_from(now);
        if (!(e.x == e.x) || std::fabs(e.x) > 60000.f) continue;
        if (std::fabs(e.y) > 60000.f || std::fabs(e.z) > 20000.f) continue;

        Vec2 o{};
        if (!world_to_screen(now, e, o, static_cast<float>(sw), static_cast<float>(sh))) continue;
        const float err = std::fabs(o.x - cx) + std::fabs(o.y - cy);
        if (err < bestErr) { bestErr = err; vmSlot = c.slot; eye = e; }
    }

    const bool haveVm = vmSlot != 0 && bestErr < sw * 0.25f;
    if (haveVm) {
        off.dwViewMatrix = vmSlot - client;
        if (verbose)
            std::printf("calib: view matrix client+0x%llX  eye (%.0f %.0f %.0f)  centre error %.1f px\n",
                        static_cast<unsigned long long>(off.dwViewMatrix), eye.x, eye.y, eye.z, bestErr);
    } else if (verbose) {
        std::printf("calib: view matrix NOT resolved (%zu shaped candidate(s), best err %.0f)\n",
                    cands.size(), bestErr);
    }

    // ---- entity system + netvars ----
    const int hpCands[]   = { 0x348, 0x344, 0x34C, 0x340, 0x350, 0x358 };
    const int teamCands[] = { 0x3E6, 0x3E4, 0x3E8, 0x3E2 };
    const int lifeCands[] = { 0x350, 0x34C, 0x354 };
    const int snCands[]   = { 0x328, 0x330, 0x320 };

    std::vector<calib::World> worlds;

    for (std::uintptr_t slot : slots) {
        const std::uint64_t v = p.read<std::uint64_t>(slot);
        if (!watch::canonical(v)) continue;
        if (v >= client && v < client + imageSize) continue;

        const std::uint64_t chunk0 = p.read<std::uint64_t>(v + 0x10);
        if (!watch::canonical(chunk0)) continue;

        // cheap sample before any expensive walk
        int vt = 0;
        for (int probe : { 0, 64, 128, 256, 512, 768 }) {
            const std::uint64_t e = p.read<std::uint64_t>(chunk0 + 120ull * probe);
            if (!watch::canonical(e)) continue;
            const std::uint64_t t = p.read<std::uint64_t>(e);
            if (t >= client && t < client + imageSize) ++vt;
        }
        if (vt < 3) continue;

        for (int cs : { 8, 16 }) {
            int good = 0;
            for (int idx = 0; idx < 4096; ++idx) {
                const std::uint64_t chunk = p.read<std::uint64_t>(
                    v + 0x10 + static_cast<std::uint64_t>(cs) * (idx >> 9));
                if (!watch::canonical(chunk)) continue;
                const std::uint64_t e = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
                if (!watch::canonical(e)) continue;
                const std::uint64_t t = p.read<std::uint64_t>(e);
                if (t >= client && t < client + imageSize) ++good;
            }
            if (good >= 20) worlds.push_back({ slot, cs, good, 0x348, 0x3E6, 0x350, 0x328 });
        }
    }

    std::sort(worlds.begin(), worlds.end(),
              [](const calib::World& a, const calib::World& b) { return a.score > b.score; });

    if (verbose) std::printf("calib: %zu candidate world(s)\n", worlds.size());

    calib::World best{};
    int bestPlayers = -1;

    auto readEnt = [&](std::uint64_t list, int cs, int idx) -> std::uint64_t {
        const std::uint64_t chunk = p.read<std::uint64_t>(
            list + 0x10 + static_cast<std::uint64_t>(cs) * (idx >> 9));
        if (!watch::canonical(chunk)) return 0;
        const std::uint64_t e = p.read<std::uint64_t>(chunk + 120ull * (idx & 0x1FF));
        if (!watch::canonical(e)) return 0;
        const std::uint64_t t = p.read<std::uint64_t>(e);
        if (t < client || t >= client + imageSize) return 0;
        return e;
    };

    for (std::size_t wi = 0; wi < worlds.size() && wi < 8; ++wi) {
        const calib::World& w = worlds[wi];
        const std::uint64_t list = p.read<std::uint64_t>(w.slot);
        if (!watch::canonical(list)) continue;

        // collect instances with a valid-looking map origin
        struct Inst { std::uint64_t ent; Vec3 org; };
        std::vector<Inst> insts;
        for (int idx = 0; idx < 4096 && insts.size() < 96; ++idx) {
            const std::uint64_t e = readEnt(list, w.chunkStride, idx);
            if (!e) continue;

            for (int sn : snCands) {
                const std::uint64_t node = p.read<std::uint64_t>(e + static_cast<std::uint64_t>(sn));
                if (!watch::canonical(node)) continue;
                const Vec3 o = p.read<Vec3>(node + off.snAbsOrigin);
                if (!(o.x == o.x) || !(o.y == o.y) || !(o.z == o.z)) continue;
                if (std::fabs(o.x) > 20000.f || std::fabs(o.y) > 20000.f) continue;
                if (std::fabs(o.z) > 5000.f) continue;
                if (o.x == 0.f && o.y == 0.f) continue;
                insts.push_back({ e, o });
                break;
            }
        }
        if (insts.empty()) continue;

        // vote for the health / team offsets that explain the most instances
        int bestPair = -1, bestHp = 0, bestTeam = 0;
        for (int hp : hpCands) {
            for (int team : teamCands) {
                int agree = 0;
                for (const Inst& in : insts) {
                    const int h = p.read<int>(in.ent + static_cast<std::uint64_t>(hp), -1);
                    const int t = p.read<int>(in.ent + static_cast<std::uint64_t>(team), -1);
                    if (h >= 1 && h <= 100 && (t == 2 || t == 3)) ++agree;
                }
                if (agree > bestPair) { bestPair = agree; bestHp = hp; bestTeam = team; }
            }
        }

        if (verbose)
            std::printf("calib: world client+0x%llX cs %d  vt %d  insts %zu  best player agree %d "
                        "(hp@0x%X team@0x%X)\n",
                        static_cast<unsigned long long>(w.slot - client), w.chunkStride, w.score,
                        insts.size(), bestPair, bestHp, bestTeam);

        if (bestPair > bestPlayers) {
            bestPlayers = bestPair;
            best = w;
            best.hpOff = bestHp;
            best.teamOff = bestTeam;
        }
    }

    if (bestPlayers < 1 || best.slot == 0) {
        if (verbose) std::printf("calib: no player-bearing world found - not in a match?\n");
        return haveVm;
    }

    off.dwEntityList = best.slot - client;
    off.entChunkStride = static_cast<std::uint64_t>(best.chunkStride);
    off.entStride = 120;
    off.m_iHealth = static_cast<std::uint64_t>(best.hpOff);
    off.m_iTeamNum = static_cast<std::uint64_t>(best.teamOff);
    off.m_pGameSceneNode = static_cast<std::uint64_t>(best.snOff);
    for (int life : lifeCands) {
        int agree = 0;
        const std::uint64_t list = p.read<std::uint64_t>(best.slot);
        for (int idx = 0; idx < 64; ++idx) {
            const std::uint64_t e = readEnt(list, best.chunkStride, idx);
            if (!e) continue;
            if (p.read<int>(e + static_cast<std::uint64_t>(life), -1) == 0) ++agree;
        }
        if (agree >= bestPlayers) { off.m_lifeState = static_cast<std::uint64_t>(life); break; }
    }

    if (verbose) {
        std::printf("calib: dwEntityList client+0x%llX  chunkStride %d\n",
                    static_cast<unsigned long long>(off.dwEntityList), best.chunkStride);
        std::printf("calib: m_iHealth 0x%llX  m_iTeamNum 0x%llX  m_lifeState 0x%llX  m_pGameSceneNode 0x%llX\n",
                    static_cast<unsigned long long>(off.m_iHealth),
                    static_cast<unsigned long long>(off.m_iTeamNum),
                    static_cast<unsigned long long>(off.m_lifeState),
                    static_cast<unsigned long long>(off.m_pGameSceneNode));
    }

    // ---- local player: the instance nearest the camera eye ----
    if (haveVm) {
        std::uint64_t localEnt = 0;
        float bestD = 1e9f;
        const std::uint64_t list = p.read<std::uint64_t>(client + off.dwEntityList);
        for (int idx = 0; idx < 4096; ++idx) {
            const std::uint64_t e = readEnt(list, static_cast<int>(off.entChunkStride), idx);
            if (!e) continue;
            if (p.read<int>(e + off.m_iHealth, -1) <= 0) continue;

            const std::uint64_t node = p.read<std::uint64_t>(e + off.m_pGameSceneNode);
            if (!watch::canonical(node)) continue;
            const Vec3 o = p.read<Vec3>(node + off.snAbsOrigin);
            const Vec3 view = p.read<Vec3>(e + off.m_vecViewOffset, { 0.f, 0.f, 64.f });
            const float d = std::sqrt((o.x + view.x - eye.x) * (o.x + view.x - eye.x) +
                                      (o.y + view.y - eye.y) * (o.y + view.y - eye.y) +
                                      (o.z + view.z - eye.z) * (o.z + view.z - eye.z));
            if (d < bestD) { bestD = d; localEnt = e; }
        }
        if (localEnt && bestD < 96.f) {
            off.localPawn = localEnt;
            if (verbose)
                std::printf("calib: local pawn 0x%llX  (%.1f units from the camera eye)\n",
                            static_cast<unsigned long long>(localEnt), bestD);
        } else if (verbose) {
            std::printf("calib: local pawn not identified (nearest %.1f units)\n", bestD);
        }
    }

    return true;
}
