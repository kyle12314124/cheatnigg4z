#pragma once
#include <cstdint>
#include <fstream>
#include <sstream>
#include <string>
#include <unordered_map>

// Every value here is bound to one client.dll build. Patch-stamped 2026-11.
// Source: cs2-dumper output published 2026-11-12 13:07:45 UTC, one day after the
// installed build (steam.inf says VersionDate Nov 11 2026, ClientVersion
// 2000943). Verified against the live process with plate.exe --sweep.
// After a CS2 update: re-dump, drop the new numbers in offsets.cfg, restart.
// Nothing in the binary changes.
struct Offsets {
    // client.dll anchors
    std::uintptr_t dwEntityList            = 0x2709010;
    std::uintptr_t dwLocalPlayerController = 0x252B0C8;
    std::uintptr_t dwLocalPlayerPawn       = 0x2553D38;
    std::uintptr_t dwViewMatrix            = 0x2559640;
    std::uintptr_t dwGlobalVars            = 0x2221AB8;
    std::uintptr_t dwGameRules             = 0x25537E8;
    std::uintptr_t dwSensitivity           = 0x2551038;
    std::uintptr_t dwSensitivity_sensitivity = 0x58;

    // Runtime address of the local pawn, filled by autocalibration. Preferred
    // over any slot: the calibrator found the object, not a pointer to it.
    std::uintptr_t localPawn               = 0;

    // CGameEntitySystem chunked walk
    std::uint64_t entChunkBase   = 0x10;
    std::uint64_t entChunkShift  = 9;
    std::uint64_t entChunkStride = 8;
    std::uint64_t entChunkMask   = 0x1FF;
    std::uint64_t entStride      = 120;

    // C_BaseEntity. m_iTeamNum and m_lifeState are 1-byte fields - reading them
    // as int32 pulls in the neighbouring bytes and produces values that look
    // almost right, which is the worst kind of wrong.
    std::uint64_t m_pGameSceneNode = 0x330;
    std::uint64_t m_iMaxHealth     = 0x348;
    std::uint64_t m_iHealth        = 0x34C;
    std::uint64_t m_lifeState      = 0x354;
    std::uint64_t m_iTeamNum       = 0x3E7;

    // C_BasePlayerPawn / C_CSPlayerPawn
    std::uint64_t m_vecViewOffset    = 0xF60;
    std::uint64_t m_angEyeAngles     = 0x3630;
    std::uint64_t m_iShotsFired      = 0x1EE8;
    // Zoom state. m_bIsScoped is the bool the HUD reads; the sensitivity factor
    // is current_fov / 90, which is the only fov number the client keeps.
    std::uint64_t m_bIsScoped        = 0x1ED0;
    std::uint64_t m_flFOVSensitivityAdjust = 0x149C;
    std::uint64_t m_pAimPunchServices = 0x1598;
    std::uint64_t vecPunchAngle      = 0x48;
    std::uint64_t m_entitySpottedState = 0x1EB8;
    std::uint64_t spotted_bSpotted   = 0x8;

    // CGameSceneNode
    std::uint64_t snAbsOrigin = 0xC8;
    std::uint64_t snDormant   = 0x103;
    std::uint64_t snModelState = 0x140;
    // Bone array: not in the schema dump, located at runtime per pawn by
    // probing for a pointer to 0x20-stride transforms inside map bounds.
    std::uint64_t snBoneArray = 0;
    std::uint64_t boneStride  = 0x20;
    std::uint64_t bonePos     = 0x0C;

    // CBasePlayerController
    std::uint64_t m_hPlayerPawn          = 0x92C;
    std::uint64_t m_sSanitizedPlayerName = 0x878;
    // Schema 2026-11: m_bIsLocalPlayerController at 0x790, m_nSplitScreenSlot at
    // 0x6CC. The player slot itself is not a field on this build - GetPlayerSlot()
    // is a method - so the slot is taken from the entity index the controller
    // occupies, which is what the mask is keyed on.
    std::uint64_t m_bIsLocalPlayerController = 0x790;
    std::uint64_t m_nSplitScreenSlot    = 0x6CC;

    static Offsets load(const char* path) {
        Offsets o;
        std::ifstream f(path);
        if (!f) return o;

        std::unordered_map<std::string, std::uint64_t> kv;
        std::string line;
        while (std::getline(f, line)) {
            if (line.empty() || line[0] == '#') continue;
            std::istringstream ss(line);
            std::string key;
            std::uint64_t val = 0;
            if (!(ss >> key >> std::hex >> val)) continue;
            kv[key] = val;
        }

#define OV(field) if (auto it = kv.find(#field); it != kv.end()) o.field = it->second;
        OV(dwEntityList) OV(dwLocalPlayerController) OV(dwLocalPlayerPawn) OV(dwViewMatrix)
        OV(dwGlobalVars) OV(dwGameRules) OV(dwSensitivity)
        OV(entChunkBase) OV(entChunkShift) OV(entChunkStride) OV(entChunkMask) OV(entStride)
        OV(m_pGameSceneNode) OV(m_iMaxHealth) OV(m_iHealth) OV(m_lifeState) OV(m_iTeamNum)
        OV(m_vecViewOffset) OV(m_angEyeAngles) OV(m_iShotsFired)
        OV(m_bIsScoped) OV(m_flFOVSensitivityAdjust)
        OV(m_pAimPunchServices) OV(vecPunchAngle)
        OV(m_entitySpottedState) OV(spotted_bSpotted)
        OV(snAbsOrigin) OV(snDormant) OV(snModelState) OV(snBoneArray)
        OV(boneStride) OV(bonePos)
        OV(m_hPlayerPawn) OV(m_sSanitizedPlayerName)
        OV(m_bIsLocalPlayerController) OV(m_nSplitScreenSlot)
        OV(localPawn)
#undef OV
        return o;
    }
};
