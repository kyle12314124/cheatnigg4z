#pragma once
#include "offsets.hpp"
#include "mem.hpp"
#include "math.hpp"
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>
#include <algorithm>
#include <unordered_map>
#include <vector>

// Bone indices as CS2 orders them, read off a live pawn's own array (--bonemap)
// instead of copied from a CS:GO table: pelvis, spine chain, then legs at
// 17-22. The old numbers put "feet" on the thigh, so boxes ended at the knees.
enum Bone : int {
    kPelvis  = 0,
    kSpine0  = 1,
    kSpine1  = 2,
    kSpine2  = 3,
    kSpine3  = 4,
    kNeck    = 5,
    kHead    = 6,
    kLShldr  = 8,
    kRShldr  = 9,
    kLElbow  = 10,
    kRElbow  = 14,
    kLHand   = 11,
    kRHand   = 15,
    kLHip    = 17,
    kRHip    = 20,
    kLKnee   = 18,
    kRKnee   = 21,
    kLFoot   = 19,
    kRFoot   = 22,
    kBoneCount = 32
};

struct Entity {
    int index = 0;
    std::uintptr_t pawn = 0;
    int health = 0;
    int team = 0;
    int life = 0;
    Vec3 origin{};
    Vec3 bones[kBoneCount]{};
    bool bone_ok[kBoneCount]{};

    // Top and bottom of the body, picked by height from the resolved bones -
    // no index table involved, so a patch that renumbers the skeleton cannot
    // put the box on the thighs again.
    Vec3 head{};
    Vec3 foot{};
    bool body_ok = false;

    bool visible = false;   // engine says the local player can see this pawn
    bool friendly = false;  // same team as us - drawn, never aimed at
    // The team byte read back as neither 2 nor 3. On a live server that happens
    // to real players - a pawn that has just spawned, or one whose controller has
    // not replicated yet - and dropping it is a player with no box. It is drawn,
    // but never aimed at, because an unknown side is not a safe side to shoot.
    bool team_known = true;
    // The network has stopped refreshing this body, so the position is the last
    // one it was seen at rather than where it is now. Drawn, but dimmed, so a
    // frozen box does not read as a bug.
    bool dormant = false;
    // The origin above came from the cache, not from a live read. Only a stale
    // position is kept out of the aim - a dormant body that still reads its own
    // origin is still where it says it is.
    bool origin_stale = false;
};

// Is this body dead? Both signals have to agree, because each one lies in a
// different situation:
//
//   - health reads 0 for a live player when the read lands mid-teardown, or in
//     team select where the preview pawn is spawned dead;
//   - the life-state byte reads "dead" for everyone in a lobby, in team select,
//     and whenever that field drifts after a patch.
//
// Gating on both means a bad byte in either one costs a box on a corpse, instead
// of blanking the whole overlay - which is what "the ESP is broken" has actually
// been, twice.
inline bool body_is_dead(int health, int life, bool class_confirmed) {
    const bool hp_zero = health <= 0;
    if (!hp_zero) return false;                 // any health at all wins
    if (!class_confirmed) return true;          // nothing to stand on
    return life > 1;                            // dead, not dying
}

// Where one pawn's skeleton actually lives this build. Resolved at runtime and
// cached per scene node, because the pointer offset moves between patches and a
// wrong guess reads quaternions as positions - which looks almost right.
struct BoneProbe {
    std::uintptr_t array = 0;
    std::uint64_t stride = 0;
    std::uint64_t pos = 0;
    std::uint64_t node_off = 0;   // scene-node offset the pointer was read from
    int score = 0;

    explicit operator bool() const { return array != 0; }
};

class Game {
public:
    Game(const Process& p, Offsets o) : p_(p), off_(o) {
        client_ = p_.module(L"client.dll");
        // module_size() walks the whole module list through GetModuleBaseNameW;
        // calling it per scan was 10 ms of cross-process queries every slice.
        client_size_ = p_.module_size(L"client.dll");
    }

    bool ok() const { return p_.ok() && client_ != 0; }
    std::uintptr_t client() const { return client_; }
    std::size_t client_size() const { return client_size_; }
    std::uint32_t pid() const { return p_.pid(); }
    const Offsets& offsets() const { return off_; }

    // Entity pointers, cached: (index, pawn). Rebuilt by refresh_candidates().
    // Rendering and aiming both consume this list; neither pays for the walk.
    struct Candidate {
        int index;
        std::uintptr_t pawn;
        // True when this entry matched the reference player-pawn vtable. That is
        // proof of class, so a later scalar read that comes back nonsense must not
        // be allowed to drop it - see snapshot().
        bool by_class = false;
    };

    std::uintptr_t entity(int idx) const {
        if (idx < 0 || idx >= 0x10000) return 0;

        // The list root only moves on map load, but reading it was a syscall per
        // entity - 256 of them per scan slice, which is most of the scan's cost.
        std::uintptr_t list = 0;
        {
            std::lock_guard<std::mutex> lk(mu_);
            if (list_ && GetTickCount64() - list_stamp_ < 1000) list = list_;
        }
        if (!list) {
            list = p_.read<std::uintptr_t>(client_ + off_.dwEntityList);
            if (!list) return 0;
            std::lock_guard<std::mutex> lk(mu_);
            list_ = list;
            list_stamp_ = GetTickCount64();
        }

        const int chunk_idx = idx >> off_.entChunkShift;
        const std::uintptr_t chunk = p_.read<std::uintptr_t>(
            list + off_.entChunkBase + off_.entChunkStride * static_cast<std::uintptr_t>(chunk_idx));
        if (!real_chunk(chunk)) return 0;

        // Resolve once, before the buffer lock: stride_in_use() takes the same
        // mutex, and re-entering it here would be a deadlock, not a slow read.
        const std::size_t pitch = static_cast<std::size_t>(stride_in_use());
        const std::size_t o = static_cast<std::size_t>(idx & off_.entChunkMask) * pitch;

        std::lock_guard<std::mutex> lk(mu_);
        ChunkBuf* buf = nullptr;
        for (ChunkBuf& c : chunks_) {
            if (c.addr == chunk) { buf = &c; break; }
        }
        if (!buf) {
            // Keep a handful of pages; entity indices cluster in one or two.
            if (chunks_.size() < 8) chunks_.emplace_back();
            buf = &chunks_.front();
            for (ChunkBuf& c : chunks_) if (c.stamp < buf->stamp) buf = &c;
            buf->addr = 0;
            buf->stamp = 0;
            buf->data.clear();
        }

        const std::uint64_t now = GetTickCount64();
        if (buf->addr != chunk || now - buf->stamp > 250) {
            const std::size_t span = static_cast<std::size_t>(0x200) * pitch;
            buf->data.resize(span);
            if (!p_.read_raw(chunk, buf->data.data(), span)) {
                buf->addr = 0;
                return 0;
            }
            buf->addr = chunk;
            buf->stamp = now;
        }

        if (o + sizeof(std::uintptr_t) > buf->data.size()) return 0;
        std::uintptr_t ent = 0;
        std::memcpy(&ent, buf->data.data() + o, sizeof ent);
        return ent;
    }

    // ---- entity list scan ----
    //
    // One *chunk* per call, not one index range: chunk i owns indices
    // [i << 9, (i << 9) + 512), and a whole chunk is one 57 KB bulk read instead
    // of 512 single-slot reads. Walking indices up to a fixed 1024 was the bug
    // that made late joiners invisible - a casual server hands out whatever slot
    // the entity system has free, which is regularly past 1024, and nothing above
    // that ceiling was ever looked at.
    static constexpr int kChunkCount = 32;   // 32 x 512 = 16384 indices, whole list

    // ---- slot pitch ----
    //
    // The entity list is an array of *chunks*, and each chunk is 512 fixed-pitch
    // slots. The pitch is the one number in this whole walk that cannot be
    // guessed: read every 0x70 when the build uses 0x78 and every slot is
    // misaligned by eight bytes per entry, so the pointer at offset 0 - the
    // entity itself - is never read. The list then looks like it holds a handful
    // of junk objects, the class filter rejects all of them, and the ESP is empty
    // while the game in front of you has fourteen live players in it.
    //
    // It is detected, not configured: our own pawn is the one entity that must be
    // in the list, so the pitch that finds it is the pitch this build uses.
    static constexpr std::uint32_t kPitchCandidates[] = { 0x78, 0x70, 0x80, 0x68, 0x88 };

    // Pure: which pitch lands a slot boundary exactly on `want`? Exposed so the
    // selftest can assert the detection without a live process.
    static std::uint32_t pitch_for(const unsigned char* buf, std::size_t n,
                                   std::uintptr_t want,
                                   const std::uint32_t* pitches, int np) {
        for (int i = 0; i < np; ++i) {
            const std::uint32_t p = pitches[i];
            if (!p) continue;
            for (std::size_t o = 0; o + sizeof(std::uintptr_t) <= n; o += p) {
                std::uintptr_t v = 0;
                std::memcpy(&v, buf + o, sizeof v);
                if (v == want) return p;
            }
        }
        return 0;
    }

    std::uint32_t stride_in_use() const {
        std::lock_guard<std::mutex> lk(mu_);
        return stride_ ? stride_ : static_cast<std::uint32_t>(off_.entStride);
    }
    std::uint32_t stride_detected() const {
        std::lock_guard<std::mutex> lk(mu_);
        return stride_;
    }

    // Is this a real chunk pointer?
    //
    // The chunk table is shorter than kChunkCount - this build has six usable
    // slots - so indices past the end read whatever follows it in engine memory.
    // Those reads come back non-null (a module address, typically) and would cost
    // a 57 KB bulk read each, every sweep, to find nothing. Chopping at the module
    // range fixes it: D3D/engine/client images live high, entity chunks live low.
    static bool real_chunk(std::uintptr_t chunk) {
        return chunk >= 0x10000ull && chunk < 0x00007F0000000000ull;
    }

    // Find the pitch by finding ourselves.
    //
    // Every candidate pitch gets one pass over the chunks; the one that (a) holds
    // a slot pointing exactly at our own pawn and (b) yields the most
    // client-class pointers in that chunk wins. The class count is what makes it
    // robust: a duplicate pointer can make a wrong pitch "find" us by accident,
    // but a wrong pitch cannot produce a whole chunk of correctly aligned
    // client-object pointers.
    //
    // Cost is one sweep of the list per candidate pitch, so a couple of
    // milliseconds, and it runs at most once every two seconds until it succeeds.
    bool probe_stride() const {
        {
            std::lock_guard<std::mutex> lk(mu_);
            if (stride_) return true;
            const std::uint64_t now = GetTickCount64();
            if (probe_at_ && now - probe_at_ < 2000) return false;
            probe_at_ = now;
        }

        std::uintptr_t me = 0;
        int lt = 0;
        if (!local_player(me, lt) || !me) return false;

        const std::uintptr_t list = p_.read<std::uintptr_t>(client_ + off_.dwEntityList);
        if (!list) return false;

        const int span = static_cast<int>(off_.entChunkMask) + 1;
        int best_hits = -1;
        std::uint32_t best = 0;

        for (std::uint32_t pitch : kPitchCandidates) {
            int hits = 0;
            bool found = false;
            for (int ci = 0; ci < kChunkCount; ++ci) {
                const std::uintptr_t chunk = p_.read<std::uintptr_t>(
                    list + off_.entChunkBase +
                    off_.entChunkStride * static_cast<std::uintptr_t>(ci));
                if (!real_chunk(chunk)) continue;

                std::vector<unsigned char> buf(static_cast<std::size_t>(pitch) *
                                               static_cast<std::size_t>(span));
                if (!p_.read_raw(chunk, buf.data(), buf.size())) continue;

                for (int slot = 0; slot < span; ++slot) {
                    std::uintptr_t e = 0;
                    std::memcpy(&e, buf.data() + static_cast<std::size_t>(slot) * pitch, sizeof e);
                    if (!e) continue;
                    if (e == me) found = true;
                    const std::uintptr_t vt = p_.read<std::uintptr_t>(e);
                    if (vt >= client_ && vt < client_ + client_size_) ++hits;
                }
                if (found) break;   // our chunk is enough to score this pitch
            }
            if (!found) continue;
            if (hits > best_hits) {
                best_hits = hits;
                best = pitch;
            }
        }

        if (!best) return false;
        std::lock_guard<std::mutex> lk(mu_);
        stride_ = best;
        return true;
    }

    void maybe_probe() const {
        if (stride_detected()) return;
        probe_stride();
    }

    void scan_chunk(int chunk_i) const {
        const std::uintptr_t list = p_.read<std::uintptr_t>(client_ + off_.dwEntityList);
        if (!list) return;

        const std::uintptr_t chunk = p_.read<std::uintptr_t>(
            list + off_.entChunkBase + off_.entChunkStride * static_cast<std::uintptr_t>(chunk_i));

        const int shift = static_cast<int>(off_.entChunkShift);
        const int span = static_cast<int>(off_.entChunkMask) + 1;
        const int lo = chunk_i << shift;
        const int hi = lo + span;

        std::uintptr_t ref_vt = 0;
        {
            std::uintptr_t lp = 0;
            int lt = 0;
            if (local_player(lp, lt)) ref_vt = p_.read<std::uintptr_t>(lp);
        }

        std::vector<Candidate> fresh;
        fresh.reserve(16);
        int junk = 0;

        if (real_chunk(chunk)) {
            const std::size_t stride = static_cast<std::size_t>(stride_in_use());
            std::vector<unsigned char> buf(stride * static_cast<std::size_t>(span));
            if (!p_.read_raw(chunk, buf.data(), buf.size())) return;   // keep what we had

            for (int slot = 0; slot < span; ++slot) {
                std::uintptr_t e = 0;
                std::memcpy(&e, buf.data() + static_cast<std::size_t>(slot) * stride, sizeof e);
                if (!e) continue;
                const std::uintptr_t vt = p_.read<std::uintptr_t>(e);
                if (vt < client_ || vt >= client_ + client_size_) continue;

                // Class filter. The reference vtable is the local pawn's class and
                // it is the cheap test - one comparison, no extra reads. But it is
                // also a single point of failure: if local_player() hands back a
                // stale pointer, ref_vt is garbage and every pawn in the lobby is
                // rejected as "other class". The whole ESP goes dark and nothing
                // in the panel says why.
                //
                // So the reference match is now an accept, not the only accept: an
                // entity whose own health and team read like a player is kept
                // regardless of class. Two reads per non-pawn entity, ~80 reads a
                // sweep over a full list, and the wall against drawing boxes on
                // weapons and props is still the health/team test.
                const bool by_class = (ref_vt && vt == ref_vt);
                if (!by_class) {
                    const int hp = health_of(e);
                    const int tm = team_of(e);
                    if (hp <= 0 || hp > 100 || (tm != 2 && tm != 3)) { ++junk; continue; }
                }
                // One pawn lives at several entity indices (the player-entity and
                // its controller-side handle both resolve to it). Adding all of
                // them draws four identical boxes per player and costs four bone
                // reads per frame, so only the lowest index is kept - it is the
                // stable one, so the smoothing state does not jump between slots.
                bool dup = false;
                for (const Candidate& f : fresh) {
                    if (f.pawn == e) { dup = true; break; }
                }
                if (dup) continue;

                fresh.push_back({ lo + slot, e, by_class });
            }
        }
        // A null chunk pointer means the engine has nothing there, so clearing the
        // range is correct - otherwise a dead index lives in the cache forever.

        std::lock_guard<std::mutex> lk(mu_);

        // No cross-chunk dedupe here.
        //
        // The same pawn legitimately appears at several indices, and the previous
        // version resolved that by keeping whichever copy had the lowest index -
        // which meant that when the low slot was recycled, the entry was erased
        // and the pawn was missing until its high slot came round again in the
        // rotation. A missing enemy for part of a second, on a map where slots
        // churn, is exactly "the ESP does not see everyone".
        //
        // Existence is now the union of every chunk, and `snapshot()` - which is
        // the only consumer - keeps one body per pawn pointer. One place decides,
        // and it cannot lose a pawn by erasing the wrong copy.

        cand_.erase(std::remove_if(cand_.begin(), cand_.end(),
                                   [lo, hi](const Candidate& c) { return c.index >= lo && c.index < hi; }),
                    cand_.end());
        cand_.insert(cand_.end(), fresh.begin(), fresh.end());
        std::sort(cand_.begin(), cand_.end(),
                  [](const Candidate& a, const Candidate& b) { return a.index < b.index; });
        cand_stamp_ = GetTickCount64();
        cand_vt_ = ref_vt;
        // Accumulated across a sweep rather than overwritten by the last chunk -
        // "0 rejected as other class" used to just mean chunk 15 was empty, which
        // is exactly the kind of number that sends you looking in the wrong place.
        if (chunk_i == 0) cand_junk_ = 0;
        cand_junk_ += junk;
    }

    // Every chunk, every time: the whole list in one pass. Sixteen 57 KB reads is
    // under a millisecond on this box, cheap enough to run on a schedule instead
    // of rotating, which is what keeps a joiner's latency at one interval rather
    // than a full rotation.
    void scan_world() const {
        maybe_probe();
        for (int i = 0; i < kChunkCount; ++i) scan_chunk(i);
    }

    // One chunk per call, rotating. Kept for the bench and for callers that want
    // to spread the cost.
    void scan_slice() const {
        scan_chunk(scan_pos_);
        scan_pos_ = (scan_pos_ + 1) % kChunkCount;
    }

    // N chunks per call, rotating. The overlay uses this: 4 chunks is ~0.4 ms of
    // process reads, small enough to run between two aim ticks, and a full sweep
    // every 4 calls means a joiner is picked up inside ~400 ms without ever
    // paying 1.7 ms in one go.
    void scan_step(int chunks = 8) const {
        maybe_probe();
        const int n = (chunks < 1) ? 1 : (chunks > kChunkCount ? kChunkCount : chunks);
        for (int i = 0; i < n; ++i) {
            scan_chunk(scan_pos_);
            scan_pos_ = (scan_pos_ + 1) % kChunkCount;
        }
    }

    void scan_all() const { scan_world(); }

    // Has the list gone stale? The overlay's render path uses this so the ESP
    // keeps working even if the aim thread is not scanning (lost focus, a stall,
    // a game that briefly fails ok()). Without it, "no new bodies" is silent.
    bool scan_stale(std::uint64_t ms = 400) const {
        std::lock_guard<std::mutex> lk(mu_);
        return cand_stamp_ == 0 || GetTickCount64() - cand_stamp_ > ms;
    }

    // Rebuild on every call; the caller decides the cadence. First call does the
    // whole list so the overlay is never blank on start-up.
    std::vector<Candidate> candidates() const {
        bool have = false;
        {
            std::lock_guard<std::mutex> lk(mu_);
            have = cand_stamp_ != 0;
        }
        if (have) scan_chunk(scan_pos_++ % kChunkCount);
        else scan_world();
        std::lock_guard<std::mutex> lk(mu_);
        return cand_;
    }

    int health_of(std::uintptr_t pawn) const { return p_.read<int>(pawn + off_.m_iHealth, 0); }
    int team_of(std::uintptr_t pawn) const {
        return static_cast<int>(p_.read<std::uint8_t>(pawn + off_.m_iTeamNum, 0));
    }
    int life_of(std::uintptr_t pawn) const {
        return static_cast<int>(p_.read<std::uint8_t>(pawn + off_.m_lifeState, 1));
    }

    // The five scalars every pass needs, in one read. Scene node, max health,
    // health, life state and team all sit inside 0xC0 bytes at 0x330 on this
    // build, and each ReadProcessMemory is its own syscall - five per pawn per
    // snapshot was most of what the walk actually cost.
    struct PawnScalars {
        std::uintptr_t scene = 0;
        int max_health = 0;
        int health = 0;
        int life = 1;
        int team = 0;
        bool ok = false;
    };

    PawnScalars read_pawn(std::uintptr_t pawn) const {
        PawnScalars s;
        if (!pawn) return s;
        const std::uint64_t lo = off_.m_pGameSceneNode;
        const std::uint64_t hi = off_.m_iTeamNum;
        if (hi <= lo) return s;
        const std::size_t span = static_cast<std::size_t>(hi + 1 - lo);
        if (span > 0x800) return s;   // a wrong offset pair must not turn into a big read

        unsigned char buf[0x800];
        if (!p_.read_raw(pawn + lo, buf, span)) return s;

        const auto at = [&](std::uint64_t o) { return buf + (o - lo); };
        std::memcpy(&s.scene, at(off_.m_pGameSceneNode), sizeof s.scene);
        std::memcpy(&s.max_health, at(off_.m_iMaxHealth), sizeof s.max_health);
        std::memcpy(&s.health, at(off_.m_iHealth), sizeof s.health);
        s.life = *at(off_.m_lifeState);
        s.team = *at(off_.m_iTeamNum);
        s.ok = true;
        return s;
    }

    // A pointer that looks like an entity: first qword is a vtable inside
    // client.dll. Cheap, and it is the only test that works when the pawn is
    // dead - health, team and life state are all zero or stale on a corpse.
    bool looks_like_entity(std::uintptr_t p) const {
        if (!p) return false;
        const std::uintptr_t vt = p_.read<std::uintptr_t>(p);
        return vt >= client_ && vt < client_ + client_size_;
    }

    bool local_player(std::uintptr_t& pawn, int& team) const {
        // Calibrated object address first - no pointer chain to get wrong.
        if (off_.localPawn && looks_like_entity(off_.localPawn)) {
            const PawnScalars s = read_pawn(off_.localPawn);
            if (s.ok && (s.team == 2 || s.team == 3)) {
                pawn = off_.localPawn;
                team = s.team;
                return true;
            }
        }

        // A static slot that holds the local pawn outright.
        //
        // Health is deliberately NOT required. It used to be, which meant the ESP
        // and the aim both went dark the moment you died - the pawn is still
        // there, the death cam still has an eye and a team, and losing the whole
        // overlay for the length of a respawn is not a feature.
        std::uintptr_t via_static = 0;
        if (off_.dwLocalPlayerPawn) {
            const std::uintptr_t direct = p_.read<std::uintptr_t>(client_ + off_.dwLocalPlayerPawn);
            if (looks_like_entity(direct)) {
                via_static = direct;
                const PawnScalars s = read_pawn(direct);
                if (s.ok && (s.team == 2 || s.team == 3)) {
                    pawn = direct;
                    team = s.team;
                    return true;
                }
            }
        }

        // Controller -> pawn handle, plus the controller as the team authority.
        // m_iTeamNum lives at the same offset on the controller, and the
        // controller's team is the one that survives death, spectator mode and a
        // half-loaded round.
        const std::uintptr_t ctrl = p_.read<std::uintptr_t>(client_ + off_.dwLocalPlayerController);
        if (!ctrl) return false;

        const int ctrl_team = static_cast<int>(p_.read<std::uint8_t>(ctrl + off_.m_iTeamNum, 0));

        const std::uint32_t handle = p_.read<std::uint32_t>(ctrl + off_.m_hPlayerPawn);
        std::uintptr_t via_ctrl = entity(static_cast<int>(handle & 0x7FFF));
        if (!looks_like_entity(via_ctrl)) via_ctrl = via_static;

        if (looks_like_entity(via_ctrl)) {
            int t = team_of(via_ctrl);
            if (t != 2 && t != 3) t = ctrl_team;
            if (t == 2 || t == 3) {
                pawn = via_ctrl;
                team = t;
                return true;
            }
        }

        // Pawn unresolvable but the controller knows the team: report the team and
        // leave the pawn as whatever we last had. Callers that need an eye still
        // fail cleanly, callers that only need "which side am I on" work.
        if (ctrl_team == 2 || ctrl_team == 3) {
            if (via_static) pawn = via_static;
            team = ctrl_team;
            return pawn != 0;
        }
        return false;
    }

    std::uintptr_t scene_node(std::uintptr_t pawn) const {
        return p_.read<std::uintptr_t>(pawn + off_.m_pGameSceneNode);
    }

    Vec3 origin_of(std::uintptr_t pawn) const {
        const std::uintptr_t sn = scene_node(pawn);
        if (!sn) return {};
        return p_.read<Vec3>(sn + off_.snAbsOrigin);
    }

    bool dormant(std::uintptr_t pawn) const {
        const std::uintptr_t sn = scene_node(pawn);
        if (!sn) return true;
        return p_.read<std::uint8_t>(sn + off_.snDormant, 0) != 0;
    }

    // Last position each pawn was seen at while it was actually networked.
    //
    // A dormant entity gets no updates, so its scene node origin can read as
    // zero or junk for the entire time the player is out of the PVS. Without a
    // memory of where they were, that player simply does not exist until they
    // walk back into range - which is the difference between a bot match (never
    // dormant, always drawn) and a real one.
    void remember_origin(std::uintptr_t pawn, const Vec3& at) const {
        std::lock_guard<std::mutex> lk(origin_mu_);
        if (last_origin_.size() > 256) last_origin_.clear();   // a new match, or slot churn
        last_origin_[pawn] = at;
    }

    bool cached_origin(std::uintptr_t pawn, Vec3& out) const {
        std::lock_guard<std::mutex> lk(origin_mu_);
        const auto it = last_origin_.find(pawn);
        if (it == last_origin_.end()) return false;
        out = it->second;
        return plausible(out);
    }

    Vec3 eye_position(std::uintptr_t pawn) const {
        const Vec3 origin = origin_of(pawn);
        const Vec3 view = p_.read<Vec3>(pawn + off_.m_vecViewOffset, { 0.f, 0.f, 64.f });
        return origin + view;
    }

    Vec3 eye_angles(std::uintptr_t pawn) const {
        return p_.read<Vec3>(pawn + off_.m_angEyeAngles);
    }

    // Rendered field of view in degrees, 4:3 horizontal. The client schema has no
    // plain fov number, so it comes from the zoom factor the engine keeps for
    // sensitivity scaling - and that factor is not in degrees. It read 0.6667
    // unscoped on this build while the rendered fov is 90, so the scale is learned
    // from that anchor every time we are unscoped and then applied while scoped.
    // Anything outside a sane range is treated as "not scoped", because a bad
    // multiplier would shrink the whole ESP to a dot.
    float view_fov(std::uintptr_t pawn) const {
        const float adj = p_.read<float>(pawn + off_.m_flFOVSensitivityAdjust, 0.f);
        const bool valid = adj > 0.005f && adj <= 2.f;
        const bool scoped = p_.read<std::uint8_t>(pawn + off_.m_bIsScoped, 0) != 0;

        if (!scoped) {
            if (valid) {
                std::lock_guard<std::mutex> lk(fov_mu_);
                fov_k_ = 90.f / adj;
                fov_adj_ = adj;
            }
            return 90.f;
        }

        float k = 0.f, anchor = 0.f;
        {
            std::lock_guard<std::mutex> lk(fov_mu_);
            k = fov_k_;
            anchor = fov_adj_;
        }
        if (!valid || k <= 0.f || (anchor > 0.f && adj >= anchor))
            return 90.f;   // unreadable, or not actually narrower than standing

        const float f = k * adj;
        return (f >= 3.f && f <= 90.f) ? f : 90.f;
    }

    // The camera the game is actually rendering with. `m_angEyeAngles` is the
    // angle the mouse controls; while firing, the engine adds the recoil punch on
    // top of it for the rendered view. Projecting from the raw eye angles ignores
    // that, so every box rode upward with the spray.
    //
    // The punch field is not zero at rest on this build (a hair under one degree
    // of yaw while standing still), so the resting value is learned as a baseline
    // and subtracted. Sign convention here: our pitch grows downward, so a
    // positive punch.x (kicked up) subtracts.
    //
    // Two things used to make the boxes shake on every shot, and both are about
    // *when* the correction is allowed to move:
    //
    //   - The baseline was re-anchored on any read of `m_iShotsFired == 0`. That
    //     fires between two taps and on the last tick of a spray while the punch
    //     is still up, so the correction collapsed to zero for one frame and came
    //     back on the next. A box that steps down and back up once per shot reads
    //     as shaking, and it only appears when you are shooting.
    //   - The raw punch was applied instantly. The engine ramps the rendered view
    //     into a new punch over a few ticks, so the correction led the view by one
    //     impulse on every shot.
    //
    // Now: the baseline only moves after a sustained rest, and the correction is
    // smoothed over ~32 ms in the same direction the engine smooths it.
    Cam camera(std::uintptr_t pawn, float recoil_scale = 1.f, float fov_override = 0.f) const {
        Cam c;
        c.eye = eye_position(pawn);
        c.fov = fov_override > 0.f ? fov_override : view_fov(pawn);
        Vec3 a = eye_angles(pawn);
        c.raw_angles = a;
        if (recoil_scale > 0.f) {
            const Vec3 p = aim_punch(pawn);
            const std::uint64_t now = GetTickCount64();
            Vec3 applied{};
            {
                std::lock_guard<std::mutex> lk(punch_mu_);

                // A rest window has to be a rest window: 400 ms of no shots, and
                // a punch small enough to be a resting offset rather than a live
                // one. The baseline then follows slowly instead of being set - if
                // the shot counter ever reads zero mid-spray, a slow follower
                // drifts a little, while a hard set snapped the correction to
                // nothing for a frame.
                const bool resting = (shots_fired(pawn) == 0) &&
                                     std::fabs(p.x) < 2.f && std::fabs(p.y) < 2.f;
                if (resting) {
                    if (!punch_rest_at_) {
                        punch_rest_at_ = now;
                        punch_base_ = p;
                        punch_base_ok_ = true;
                    } else if (now - punch_rest_at_ >= 400) {
                        const std::uint64_t bdt = punch_base_at_ ? (now - punch_base_at_) : 0;
                        const float bk = bdt ? std::min(1.f, static_cast<float>(bdt) / 2000.f) : 0.02f;
                        punch_base_.x += (p.x - punch_base_.x) * bk;
                        punch_base_.y += (p.y - punch_base_.y) * bk;
                        punch_base_at_ = now;
                    }
                } else {
                    punch_rest_at_ = 0;
                }

                const Vec3 b = punch_base_ok_ ? punch_base_ : Vec3{};
                Vec3 want{ (p.x - b.x) * recoil_scale, (p.y - b.y) * recoil_scale, 0.f };
                if (std::fabs(want.x) < 0.02f) want.x = 0.f;   // deadband: stops sub-degree twitch
                if (std::fabs(want.y) < 0.02f) want.y = 0.f;

                const std::uint64_t dt = punch_at_ ? (now - punch_at_) : 0;
                punch_at_ = now;
                const float k = dt ? std::min(1.f, static_cast<float>(dt) / 32.f) : 1.f;
                punch_applied_.x += (want.x - punch_applied_.x) * k;
                punch_applied_.y += (want.y - punch_applied_.y) * k;

                // A real jump (respawn, weapon switch, death) is not recoil and
                // must not be smeared into a slide.
                if (std::fabs(want.x - punch_applied_.x) > 12.f) punch_applied_.x = want.x;
                if (std::fabs(want.y - punch_applied_.y) > 12.f) punch_applied_.y = want.y;

                applied = punch_applied_;
            }

            c.punch = applied;
            a.x -= applied.x;
            a.y += applied.y;
        }
        c.angles = a;
        return c;
    }

    // Recoil lives behind a services pointer on the pawn, not inline.
    Vec3 aim_punch(std::uintptr_t pawn) const {
        const std::uintptr_t svc = p_.read<std::uintptr_t>(pawn + off_.m_pAimPunchServices);
        if (!svc) return {};
        return p_.read<Vec3>(svc + off_.vecPunchAngle);
    }

    int shots_fired(std::uintptr_t pawn) const {
        return p_.read<int>(pawn + off_.m_iShotsFired, 0);
    }

    bool spotted(std::uintptr_t pawn) const {
        return p_.read<std::uint8_t>(pawn + off_.m_entitySpottedState + off_.spotted_bSpotted, 0) != 0;
    }

    // What the engine believes about one pawn's visibility, before we decide
    // anything. Kept separate so `--vis` can print the raw truth and prove the
    // interpretation instead of asking the reader to trust it.
    struct VisInfo {
        bool spotted = false;      // m_bSpotted - "someone has eyes on this"
        std::uint64_t mask = 0;    // m_bSpottedByMask, one bit per observer slot
        int bit = -1;              // observer bit we looked at (0..63), -1 = none
        bool mine = false;         // that bit is set: *I* can see this pawn
    };

    // viewer_bit is a player slot (0..63), not a slot+1 and not an entity index.
    VisInfo visibility(std::uintptr_t pawn, int viewer_bit) const {
        VisInfo v;
        if (!off_.m_entitySpottedState) return v;
        const std::uintptr_t base = pawn + off_.m_entitySpottedState + off_.spotted_bSpotted;

        std::uint32_t words[3] = {};   // bSpotted (byte) + mask[0] + mask[1]
        if (!p_.read_raw(base, words, sizeof words)) return v;

        v.spotted = (words[0] & 0xFFu) != 0;
        v.mask = (static_cast<std::uint64_t>(words[2]) << 32) | words[1];
        v.bit = viewer_bit;
        if (viewer_bit >= 0 && viewer_bit < 64)
            v.mine = ((v.mask >> viewer_bit) & 1ull) != 0;
        return v;
    }

    std::uintptr_t local_controller() const {
        return p_.read<std::uintptr_t>(client_ + off_.dwLocalPlayerController);
    }

    // Entity index of the local controller, found by pointer equality. The mask
    // needs it: controllers occupy chunk-relative slots 1..64, and
    // m_bSpottedByMask is keyed by that slot minus one - the same convention as
    // entity index 1 == player slot 0.
    //
    // Controllers are not in the first chunk on this build (they sit past index
    // 2048), so every chunk is walked, one bulk read each, rather than 4096
    // single-slot reads.
    int find_local_controller_index() const {
        const std::uintptr_t ctrl = local_controller();
        if (!ctrl) return 0;
        const std::uintptr_t list = p_.read<std::uintptr_t>(client_ + off_.dwEntityList);
        if (!list) return 0;

        const int shift = static_cast<int>(off_.entChunkShift);
        const int mask = static_cast<int>(off_.entChunkMask);
        const std::size_t stride = static_cast<std::size_t>(stride_in_use());

        // Every chunk, not the first eight. Controllers on this build start past
        // index 2048, and a busy server hands out slots well past 4096 - a
        // controller outside the walked range means no player slot, which means no
        // observer bit for the wall check.
        for (int chunk_i = 0; chunk_i < kChunkCount; ++chunk_i) {
            const std::uintptr_t chunk = p_.read<std::uintptr_t>(
                list + off_.entChunkBase +
                off_.entChunkStride * static_cast<std::uintptr_t>(chunk_i));
            if (!real_chunk(chunk)) continue;

            std::vector<unsigned char> buf(stride * 0x200);
            if (!p_.read_raw(chunk, buf.data(), buf.size())) continue;

            for (std::size_t slot = 0; slot <= static_cast<std::size_t>(mask); ++slot) {
                std::uintptr_t e = 0;
                std::memcpy(&e, buf.data() + slot * stride, sizeof e);
                if (e != ctrl) continue;
                const int idx = (chunk_i << shift) | static_cast<int>(slot);
                std::lock_guard<std::mutex> lk(mu_);
                ctrl_index_ = idx;
                return idx;
            }
        }
        return 0;
    }

    // Player slot (0..63) = the bit m_bSpottedByMask carries for us. There is no
    // slot field on the controller on this build (GetPlayerSlot() is a method),
    // so it is derived from the controller's entity index, and only that index is
    // trusted - a wrong bit means a wall check that silently lies.
    //
    // Returns -1 when the controller is not in the list (menu, connecting), which
    // makes callers fall back rather than index the mask with a guess.
    int player_slot() const {
        const std::uint64_t now = GetTickCount64();
        {
            std::lock_guard<std::mutex> lk(mu_);
            if (slot_stamp_ && now - slot_stamp_ < 2000) return slot_;
        }

        int idx = 0;
        {
            std::lock_guard<std::mutex> lk(mu_);
            idx = ctrl_index_;
        }

        // The cached index is only valid while it still resolves to the current
        // controller. Leaving a match and joining another changes the player, and
        // a stale index would hand us a teammate's bit - the exact bug this whole
        // path exists to avoid.
        const std::uintptr_t ctrl = local_controller();
        if (idx > 0 && (!ctrl || entity(idx) != ctrl)) {
            idx = 0;
            std::lock_guard<std::mutex> lk(mu_);
            ctrl_index_ = 0;
        }
        if (!idx) idx = find_local_controller_index();

        int s = -1;
        if (idx > 0) {
            const int within = idx & static_cast<int>(off_.entChunkMask);
            if (within >= 1 && within <= 64) s = within - 1;
        }

        // The derivation is a convention about where controllers live in the
        // entity list; the score is evidence from our own eyes. Where the evidence
        // is unambiguous it wins, and the derived number is kept for display.
        const int agreed = calibrated_slot(s);
        {
            std::lock_guard<std::mutex> lk(mu_);
            slot_ = agreed;
            slot_stamp_ = now;
            slot_derived_ = s;
        }
        return agreed;
    }

    // Which bit the derived slot was, for the panel and --vis to show next to the
    // one actually in use.
    int derived_slot() const {
        std::lock_guard<std::mutex> lk(mu_);
        return slot_derived_;
    }

    // Effective or not, the calibration counters are worth exposing: they are the
    // only place the engine's answer can be checked against our own view.
    void bit_scores(int& front, int& back, int& front_set, int& back_set, int bit) const {
        std::lock_guard<std::mutex> lk(bit_mu_);
        front = static_cast<int>(calib_front_[bit & 63]);
        back = static_cast<int>(calib_back_[bit & 63]);
        front_set = static_cast<int>(calib_front_set_[bit & 63]);
        back_set = static_cast<int>(calib_back_set_[bit & 63]);
    }

    // The mask bit that follows our camera. A bit that is "me" is set far more
    // often for pawns in front of our crosshair than for pawns behind us; a
    // teammate's bit does not care where we look. Counters are cheap (64 ints per
    // pawn per frame) and only ever *override* the derived slot when the winner is
    // clearly ahead of the runner-up.
    void update_bit_scores(float dot, std::uint64_t mask) const {
        if (!mask) return;
        std::lock_guard<std::mutex> lk(bit_mu_);
        if (dot > 0.5f) {
            for (int b = 0; b < 64; ++b) {
                ++calib_front_[b];
                if ((mask >> b) & 1ull) ++calib_front_set_[b];
            }
        } else if (dot < -0.5f) {
            for (int b = 0; b < 64; ++b) {
                ++calib_back_[b];
                if ((mask >> b) & 1ull) ++calib_back_set_[b];
            }
        }
    }

    int calibrated_slot(int derived) const {
        std::lock_guard<std::mutex> lk(bit_mu_);
        int best = -1, second = -1;
        double best_score = -1e9, second_score = -1e9;

        for (int b = 0; b < 64; ++b) {
            const long n = calib_front_set_[b] + calib_back_set_[b];
            if (n < 12) continue;
            const double fr = 100.0 * static_cast<double>(calib_front_set_[b]) /
                              static_cast<double>(calib_front_[b] ? calib_front_[b] : 1);
            const double bk = 100.0 * static_cast<double>(calib_back_set_[b]) /
                              static_cast<double>(calib_back_[b] ? calib_back_[b] : 1);
            const double sc = fr - bk;
            if (sc > best_score) {
                second = best;
                second_score = best_score;
                best = b;
                best_score = sc;
            } else if (sc > second_score) {
                second = b;
                second_score = sc;
            }
        }

        // The derived bit is already ahead of both: nothing to fix.
        if (best < 0) return derived;
        if (best == derived) return derived;

        const bool decisive = best_score >= 20.0 &&
                              (second < 0 || best_score >= second_score + 10.0);
        return decisive ? best : derived;
    }

    // Strictly *our* eyes: the bit for our own slot, nothing else. A teammate
    // spotting the body does not count, which is the whole point - a box that
    // appears because someone else is looking is a box through a wall.
    //
    // With no resolved slot the honest reading is m_bSpotted (the engine's own
    // "somebody sees this") rather than a fabricated bit; --vis prints which of
    // the two you are getting.
    bool visible_to(std::uintptr_t pawn) const {
        const int slot = player_slot();
        if (slot < 0) return spotted(pawn);
        return visibility(pawn, slot).mine;
    }

    // Kept for diagnostics that want the raw index.
    int viewer_slot() const {
        std::lock_guard<std::mutex> lk(mu_);
        return ctrl_index_;
    }

    Mat4 view_matrix() const { return p_.read<Mat4>(client_ + off_.dwViewMatrix); }

    std::string local_name() const {
        const std::uintptr_t ctrl = p_.read<std::uintptr_t>(client_ + off_.dwLocalPlayerController);
        if (!ctrl) return {};
        char buf[64]{};
        const std::uintptr_t str = p_.read<std::uintptr_t>(ctrl + off_.m_sSanitizedPlayerName);
        if (str && p_.read_raw(str, buf, sizeof buf - 1)) return std::string(buf);
        return {};
    }

    static bool plausible(const Vec3& v) {
        return v.x == v.x && v.y == v.y && v.z == v.z &&
               std::fabs(v.x) < 20000.f && std::fabs(v.y) < 20000.f &&
               std::fabs(v.z) < 5000.f && !(v.x == 0.f && v.y == 0.f && v.z == 0.f);
    }

    // A candidate only counts if it looks like a skeleton for *this* pawn:
    // pelvis on the origin, head roughly 40-120 units above it, and most of the
    // chain within a body's reach. Bounds alone are not enough - a 0x20-stride
    // float run passes those all day, and reading a quaternion as a position
    // gives numbers that are plausible and wrong.
    int score_bones(const BoneProbe& bp, const Vec3& origin) const {
        if (!bp.array) return 0;

        int hits = 0;
        for (int b = 0; b <= kRFoot; ++b) {
            const Vec3 v = p_.read<Vec3>(bp.array + bp.stride * b + bp.pos);
            if (plausible(v) && dist_units(v, origin) < 150.f) ++hits;
        }

        int score = hits;   // up to 19
        const Vec3 pelvis = p_.read<Vec3>(bp.array + bp.pos);
        if (plausible(pelvis) && dist_units(pelvis, origin) < 48.f) score += 6;

        const Vec3 head = p_.read<Vec3>(bp.array + bp.stride * kHead + bp.pos);
        if (plausible(head)) {
            const float dz = head.z - origin.z;
            if (dz > 40.f && dz < 120.f) score += 6;
            if (dist_units(head, origin) < 120.f) score += 3;
        }
        return score;
    }

    // Pointer offset window that has held the model state across builds, plus
    // the two CTransform layouts seen in the wild (position at 0xC or 0x10).
    BoneProbe resolve_bones(std::uintptr_t pawn, bool log = false) const {
        const std::uintptr_t sn = scene_node(pawn);
        if (!sn) return {};
        const Vec3 origin = origin_of(pawn);
        if (!plausible(origin)) return {};

        {
            std::lock_guard<std::mutex> lk(mu_);
            const auto it = bone_cache_.find(sn);
            if (it != bone_cache_.end()) {
                if (log) report(sn, it->second);
                return it->second;
            }
        }

        std::uint64_t pos_cand[3] = { off_.bonePos ? off_.bonePos : 0x0, 0x0, 0x10 };
        if (!off_.bonePos) { pos_cand[0] = 0x0; pos_cand[1] = 0xC; pos_cand[2] = 0x10; }
        std::uint64_t offsets[80];
        int n_off = 0;
        // Explicit config value first, then the offsets that have carried the
        // model state on recent builds, then the full window.
        if (off_.snBoneArray) offsets[n_off++] = off_.snBoneArray;
        for (const std::uint64_t o : { 0x1C0ull, 0x1E0ull, 0x1A0ull, 0x1B0ull, 0x180ull, 0x160ull }) {
            offsets[n_off++] = o;
        }
        for (std::uint64_t o = 0x100; o <= 0x340 && n_off < 80; o += 8) {
            offsets[n_off++] = o;
        }

        BoneProbe best;
        for (int i = 0; i < n_off; ++i) {
            const std::uintptr_t cand = p_.read<std::uintptr_t>(sn + offsets[i]);
            if (!cand || cand < 0x10000) continue;

            for (const std::uint64_t pos : pos_cand) {
                BoneProbe bp;
                bp.array = cand;
                bp.stride = off_.boneStride ? off_.boneStride : 0x20;
                bp.pos = pos;
                bp.node_off = offsets[i];
                bp.score = score_bones(bp, origin);
                if (bp.score > best.score) best = bp;
            }
            if (best.score >= 26) break;   // good enough, stop paying for reads
        }

        if (best.score < 12) best = {};    // nothing convincing: draw nothing, not garbage

        {
            std::lock_guard<std::mutex> lk(mu_);
            if (bone_cache_.size() > 512) bone_cache_.clear();
            bone_cache_[sn] = best;
        }
        if (log) report(sn, best);
        return best;
    }

    void clear_bone_cache() const {
        std::lock_guard<std::mutex> lk(mu_);
        bone_cache_.clear();
    }

    // Read-only view for the render and aim paths: never triggers the walk, so a
    // frame can never stall behind a few thousand process reads.
    std::vector<Candidate> cand_snapshot() const {
        std::lock_guard<std::mutex> lk(mu_);
        return cand_;
    }

    // force = the caller needs fresh positions this instant (the aim solver);
    // otherwise a short window is shared, because two threads asking inside the
    // same frame should not pay for two walks over the same bodies.
    //
    // sparse = only the bones a solver needs (pelvis..head, one 0xE0 read) instead
    // of the whole 32-bone skeleton (0x400). The aim thread runs 250 times a
    // second and never draws, so it takes the cheap read; the render path takes
    // the full one. The cache is keyed on it, or a sparse list would be handed to
    // the ESP and every box would lose its skeleton.
    // Why a pawn the list offered did not become an Entity. Filled only when the
    // caller passes a vector, so the hot path pays nothing.
    struct Drop {
        int index;
        const char* why;
    };

    std::vector<Entity> snapshot(int local_team, const std::uintptr_t local_pawn,
                                 bool force = false, bool sparse = false,
                                 std::vector<Drop>* drops = nullptr,
                                 bool include_team = false) const {
        {
            std::lock_guard<std::mutex> lk(mu_);
            if (!force && snap_ok_ && snap_sparse_ == sparse &&
                GetTickCount64() - snap_stamp_ <= 8 &&
                snap_team_ == local_team && snap_pawn_ == local_pawn &&
                snap_inc_ == include_team) {
                return snap_;
            }
        }

        std::vector<Entity> out;
        out.reserve(16);

        const std::vector<Candidate> cands = cand_snapshot();

        // One body per pawn. The list can hold the same pawn at several indices;
        // keeping the first (the lowest, since the list is sorted) is stable
        // across sweeps, so the smoothing state keyed on the index does not jump.
        std::vector<std::uintptr_t> seen_pawn;
        seen_pawn.reserve(cands.size());

        // Slot and view direction are the same for every body this pass.
        const int slot = player_slot();
        const Vec3 eye_ang = eye_angles(local_pawn);
        const float cpr = eye_ang.x * kDeg2Rad;
        const float cyr = eye_ang.y * kDeg2Rad;
        const Vec3 fwd{ std::cos(cpr) * std::cos(cyr), std::cos(cpr) * std::sin(cyr),
                        -std::sin(cpr) };

        for (const Candidate& c : cands) {
            Entity e;
            e.index = c.index;
            e.pawn = c.pawn;
            const auto drop = [&](const char* why) {
                if (drops) drops->push_back({ c.index, why });
            };

            if (!e.pawn) { drop("no pawn pointer"); continue; }
            if (e.pawn == local_pawn) { drop("this is us"); continue; }

            bool dup = false;
            for (std::uintptr_t p : seen_pawn) if (p == e.pawn) { dup = true; break; }
            if (dup) { drop("same pawn at a higher index"); continue; }
            seen_pawn.push_back(e.pawn);

            // Health, team, life state and the scene node in one read: they all
            // live in the same 0xC0 bytes, and four separate syscalls per body was
            // the bulk of the walk's cost.
            const PawnScalars ps = read_pawn(e.pawn);
            if (!ps.ok) { drop("scalars unreadable"); continue; }
            e.health = ps.health;
            e.team = ps.team;
            e.life = ps.life;
            // Class is proof, scalars are evidence. Two failure modes have to be
            // survived here, and only the combination of both signals is allowed
            // to drop a body:
            //
            //   - a class-confirmed pawn whose health read comes back 0 or
            //     garbage. It is still a player; drawing it with a clamped number
            //     beats losing a live enemy to one bad read.
            //   - a life-state byte that reads "dead" for everyone, which happens
            //     in team select, in a lobby, and whenever that field drifts after
            //     a patch. Gating the whole ESP on it turns the screen black and
            //     looks exactly like "the ESP is broken".
            //
            // Dead is therefore only dead when the health agrees: no health AND a
            // life state past dying. Either signal alone is not enough.
            const bool hp_zero = (e.health <= 0);
            const bool life_dead = (e.life > 1);
            if (body_is_dead(e.health, e.life, c.by_class)) {
                drop(hp_zero && life_dead ? "dead: zero health, life state gone"
                                          : "zero health, class unconfirmed");
                continue;
            }
            if (e.health < 0 || e.health > 100) e.health = 100;   // display only
            e.team_known = (e.team == 2 || e.team == 3);
            e.friendly = e.team_known && (e.team == local_team);

            // The team byte is the one scalar that reads back as zero for a real
            // player on a live server - a fresh spawn, a controller that has not
            // replicated yet. The old code dropped anything that was not 2 or 3,
            // which is a player with no box and no line in the panel.
            //
            // The ESP draws it; the aim does not. An unknown side is not a safe
            // side to shoot, so it is excluded from the aim snapshot by the same
            // path that excludes teammates.
            if (!e.team_known) {
                if (!include_team) { drop("unknown team (aim view)"); continue; }
            } else if (e.friendly && !include_team) {
                drop("teammate");
                continue;
            }

            // A dormant body is not on screen - the engine is not drawing it - so
            // its position is last-known and shooting at it would be shooting at a
            // memory. The ESP still draws it; the aim never sees it.
            //
            // Gated on a *stale* origin rather than on dormancy alone: a dormant
            // entity that still reads its own node origin is where it says it is,
            // and excluding those would quietly empty the aim list on a server
            // that marks pawns dormant aggressively.
            if (e.origin_stale && !include_team) { drop("stale position (aim view)"); continue; }

            const std::uintptr_t sn = ps.scene;
            if (!sn) { drop("no scene node"); continue; }

            const bool is_dormant = p_.read<std::uint8_t>(sn + off_.snDormant, 0) != 0;
            e.dormant = is_dormant;
            e.origin = p_.read<Vec3>(sn + off_.snAbsOrigin);
            if (!plausible(e.origin)) {
                // Dormant means "not networked to you". Nothing refreshes that
                // entity, so its scene node can read zero or stale junk for as
                // long as the player stays out of the PVS - and on a live server
                // that is most of the match, not a frame. A body dropped here is
                // missing for all of it, which is the "not all players are shown"
                // report, and it is invisible on a bot match because a bot on a
                // listen server is never dormant.
                //
                // Falling back to the last position the player was actually seen
                // at is a stale box. Absent is a player with no box at all, and
                // stale beats absent every time.
                Vec3 cached{};
                if (cached_origin(e.pawn, cached)) {
                    e.origin = cached;
                    e.origin_stale = true;
                } else {
                    drop(is_dormant ? "dormant, never seen" : "origin implausible");
                    continue;
                }
            } else {
                remember_origin(e.pawn, e.origin);
            }

            // One mask read per pawn: it decides visibility and feeds the bit
            // scorer, so there is no second read of the same field.
            const VisInfo vis = visibility(e.pawn, slot);
            e.visible = (slot >= 0) ? vis.mine : vis.spotted;
            if (vis.mask && local_pawn) {
                const Vec3 d = e.origin - eye_position(local_pawn);
                const float len = d.length();
                if (len > 1.f) update_bit_scores((d.x * fwd.x + d.y * fwd.y + d.z * fwd.z) / len,
                                                 vis.mask);
            }

            const BoneProbe bp = resolve_bones(e.pawn);
            if (bp) {
                // One span read for the whole skeleton instead of 32 separate
                // 12-byte reads - this is the aim thread's hot path. A solver
                // only needs pelvis..head, which is 7 bones, not 32.
                const int count = sparse ? (kHead + 1) : kBoneCount;
                const std::size_t span = static_cast<std::size_t>(bp.stride) * count;
                unsigned char buf[0x20 * kBoneCount] = {};
                if (span <= sizeof buf && p_.read_raw(bp.array, buf, span)) {
                    for (int b = 0; b < count; ++b) {
                        Vec3 v{};
                        const std::size_t at = static_cast<std::size_t>(bp.stride) * b + bp.pos;
                        if (at + sizeof v > span) break;
                        std::memcpy(&v, buf + at, sizeof v);
                        if (!plausible(v)) continue;
                        e.bones[b] = v;
                        e.bone_ok[b] = true;
                    }
                }
            }

            if (sparse) {
                // No feet to derive from, and no need: the head bone is the point
                // a solver aims at, the pelvis is the bottom for the distance test.
                if (e.bone_ok[kHead]) {
                    e.head = e.bones[kHead];
                    e.body_ok = true;
                }
                if (e.bone_ok[kPelvis]) e.foot = e.bones[kPelvis];
            } else {
                // Derive the body's top and bottom from geometry: highest bone near
                // the pelvis column is the head, lowest is a foot. Bone 27-style
                // attachments sit hundreds of units away and are excluded by the
                // horizontal gate.
                {
                    const Vec3 base = e.bone_ok[kPelvis] ? e.bones[kPelvis] : e.origin;
                    float hi = -1e9f, lo = 1e9f;
                    Vec3 top{}, bot{};
                    for (int b = 0; b < kBoneCount; ++b) {
                        if (!e.bone_ok[b]) continue;
                        const Vec3& v = e.bones[b];
                        const float hx = v.x - base.x;
                        const float hy = v.y - base.y;
                        if (hx * hx + hy * hy > 30.f * 30.f) continue;
                        if (v.z > hi) { hi = v.z; top = v; }
                        if (v.z < lo) { lo = v.z; bot = v; }
                    }
                    if (hi > -1e8f && lo < 1e8f && hi - lo > 20.f && hi - lo < 120.f) {
                        e.head = top;
                        e.foot = bot;
                        e.body_ok = true;
                    }
                }
            }

            out.push_back(e);
        }

        {
            std::lock_guard<std::mutex> lk(mu_);
            snap_ = out;
            snap_stamp_ = GetTickCount64();
            snap_team_ = local_team;
            snap_pawn_ = local_pawn;
            snap_sparse_ = sparse;
            snap_inc_ = include_team;
            snap_ok_ = true;
        }
        return out;
    }

    // Same walk, no filtering: everything the list offers with a verdict, so a
    // player that never appears on screen can be explained instead of guessed at.
    void dump_candidates() const {
        {
            std::lock_guard<std::mutex> lk(mu_);
            std::printf("  pawn vtable 0x%llX   %zu candidate(s)   %d rejected as other class\n\n",
                        static_cast<unsigned long long>(cand_vt_), cand_.size(), cand_junk_);
        }
        std::printf("  idx  pawn                  hp team life dorm   origin                 verdict\n");
        for (const Candidate& c : candidates()) {
            const int hp = health_of(c.pawn);
            const int team = team_of(c.pawn);
            const int life = life_of(c.pawn);
            const std::uintptr_t sn = scene_node(c.pawn);
            const int dorm = sn ? p_.read<std::uint8_t>(sn + off_.snDormant, 0) : -1;
            const Vec3 org = sn ? p_.read<Vec3>(sn + off_.snAbsOrigin) : Vec3{};

            const char* verdict = "drawn";
            if (hp <= 0 || hp > 100) verdict = "health";
            else if (life > 1) verdict = "life/dead";
            else if (team != 2 && team != 3) verdict = "team";
            else if (!plausible(org)) verdict = "no origin";
            else if (dorm) verdict = "dormant+origin";

            std::printf("  %4d 0x%012llX %3d %4d %4d %4d  %7.0f %7.0f %7.0f  %s\n",
                        c.index, static_cast<unsigned long long>(c.pawn), hp, team, life, dorm,
                        static_cast<double>(org.x), static_cast<double>(org.y),
                        static_cast<double>(org.z), verdict);
        }
    }

private:
    void report(std::uintptr_t sn, const BoneProbe& bp) const {
        char buf[192];
        std::snprintf(buf, sizeof buf,
                      "  bones sn 0x%llX array 0x%llX stride 0x%llX pos 0x%llX score %d\n",
                      static_cast<unsigned long long>(sn),
                      static_cast<unsigned long long>(bp.array),
                      static_cast<unsigned long long>(bp.stride),
                      static_cast<unsigned long long>(bp.pos), bp.score);
        std::fputs(buf, stdout);
    }

    const Process& p_;
    Offsets off_;
    std::uintptr_t client_ = 0;
    std::size_t client_size_ = 0;

    // Snapshot runs on the render thread, aim on its own thread; the cache is
    // the only shared mutable state.
    mutable std::mutex mu_;
    mutable std::unordered_map<std::uintptr_t, BoneProbe> bone_cache_;

    // Last known good position per pawn, for bodies the network has stopped
    // refreshing. Written by both the render and the aim thread.
    mutable std::mutex origin_mu_;
    mutable std::unordered_map<std::uintptr_t, Vec3> last_origin_;

    // Entity indices worth inspecting, cached so the aim thread does not pay the
    // full 2048-slot walk on every tick.
    mutable std::vector<Candidate> cand_;
    mutable std::uint64_t cand_stamp_ = 0;
    mutable std::uintptr_t cand_vt_ = 0;
    mutable int cand_junk_ = 0;
    mutable int scan_pos_ = 0;             // chunk cursor for the rotating scan
    mutable std::uint32_t stride_ = 0;     // detected slot pitch; 0 = not detected yet
    mutable std::uint64_t probe_at_ = 0;   // last detection attempt, for the cooldown
    mutable int ctrl_index_ = 0;   // local controller's entity index (0 = not found)
    mutable std::uintptr_t list_ = 0;   // cached entity list root
    mutable std::uint64_t list_stamp_ = 0;    mutable int slot_ = -1;        // observer bit in use, 0..63 (-1 = unknown)
    mutable int slot_derived_ = -1; // what the controller index alone implied
    mutable std::uint64_t slot_stamp_ = 0;

    // Bit scoring, shared between the render and aim snapshots.
    mutable std::mutex bit_mu_;
    mutable int calib_front_[64]{};
    mutable int calib_front_set_[64]{};
    mutable int calib_back_[64]{};
    mutable int calib_back_set_[64]{};

    mutable std::vector<Entity> snap_;
    mutable std::uint64_t snap_stamp_ = 0;
    mutable int snap_team_ = 0;
    mutable std::uintptr_t snap_pawn_ = 0;
    mutable bool snap_sparse_ = false;
    mutable bool snap_inc_ = false;
    mutable bool snap_ok_ = false;

    // Resting punch, learned while no shots are being fired. Guarded separately
    // because camera() is called from the aim thread and the render thread.
    mutable std::mutex punch_mu_;
    mutable Vec3 punch_base_{};
    mutable bool punch_base_ok_ = false;
    mutable std::uint64_t punch_rest_at_ = 0;   // start of the current no-fire streak
    mutable std::uint64_t punch_base_at_ = 0;   // last baseline follow step
    mutable std::uint64_t punch_at_ = 0;        // last correction step
    mutable Vec3 punch_applied_{};              // smoothed correction in use

    // Zoom scale: sensitivity factor -> degrees. Anchored while unscoped.
    mutable std::mutex fov_mu_;
    mutable float fov_k_ = 135.f;   // 90 / 0.6667, the anchor seen on this build
    mutable float fov_adj_ = 0.f;   // last unscoped factor

    struct ChunkBuf {
        std::uintptr_t addr = 0;
        std::uint64_t stamp = 0;
        std::vector<unsigned char> data;
    };
    mutable std::vector<ChunkBuf> chunks_;
};
