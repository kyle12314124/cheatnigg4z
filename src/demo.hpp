#pragma once
#include "game.hpp"
#include <cmath>

// Camera at origin looking down +X, CS-style 90 hfov, for renderer/aim tests
// with cs2.exe closed.
inline Mat4 demo_view(float aspect) {
    const float vfov = 2.f * std::atan(std::tan(1.5707963f * 0.5f) / aspect);
    const float sy = 1.f / std::tan(vfov * 0.5f);
    const float sx = sy / aspect;

    Mat4 vm{};
    vm.m[0][1] = sx;   // lateral = +Y, scaled by horizontal fov
    vm.m[1][2] = sy;   // vertical = +Z, scaled by vertical fov
    vm.m[3][0] = 1.f;  // depth = +X, so w = x
    return vm;
}

// Simple upright body, feet on <base>, 72 units tall.
inline void demo_body(Entity& e, const Vec3& base) {
    const Vec3 up = { 0.f, 0.f, 1.f };
    e.bones[kPelvis] = base + up * 36.f;
    e.bones[kSpine0] = base + up * 44.f;
    e.bones[kSpine1] = base + up * 50.f;
    e.bones[kSpine2] = base + up * 56.f;
    e.bones[kSpine3] = base + up * 62.f;
    e.bones[kNeck]   = base + up * 66.f;
    e.bones[kHead]   = base + up * 72.f;
    e.bones[kLShldr] = base + up * 60.f + Vec3{ 0.f, -8.f, 0.f };
    e.bones[kRShldr] = base + up * 60.f + Vec3{ 0.f, 8.f, 0.f };
    e.bones[kLElbow] = base + up * 48.f + Vec3{ 0.f, -12.f, 0.f };
    e.bones[kRElbow] = base + up * 48.f + Vec3{ 0.f, 12.f, 0.f };
    e.bones[kLHand]  = base + up * 38.f + Vec3{ 0.f, -10.f, 0.f };
    e.bones[kRHand]  = base + up * 38.f + Vec3{ 0.f, 10.f, 0.f };
    e.bones[kLHip]   = base + up * 34.f + Vec3{ 0.f, -7.f, 0.f };
    e.bones[kRHip]   = base + up * 34.f + Vec3{ 0.f, 7.f, 0.f };
    e.bones[kLKnee]  = base + up * 18.f + Vec3{ 0.f, -6.f, 0.f };
    e.bones[kRKnee]  = base + up * 18.f + Vec3{ 0.f, 6.f, 0.f };
    e.bones[kLFoot]  = base + Vec3{ 0.f, -6.f, 0.f };
    e.bones[kRFoot]  = base + Vec3{ 0.f, 6.f, 0.f };
    // Only the bones that were actually placed count as present, otherwise the
    // renderer draws lines to world origin.
    for (int b = 0; b <= kRFoot; ++b) e.bone_ok[b] = true;
}

inline void make_demo_scene(std::vector<Entity>& ents, Mat4& vm, Vec3& eye, float aspect) {
    vm = demo_view(aspect);
    eye = { 0.f, 0.f, 0.f };

    ents.clear();
    const float dist[3] = { 220.f, 340.f, 520.f };
    const float side[3] = { -70.f, 30.f, 120.f };
    for (int i = 0; i < 3; ++i) {
        Entity e;
        e.index = i + 1;
        e.health = 100 - i * 30;
        e.team = 3;
        e.life = 0;
        e.origin = { dist[i], side[i], 0.f };
        demo_body(e, e.origin);
        ents.push_back(e);
    }
}
