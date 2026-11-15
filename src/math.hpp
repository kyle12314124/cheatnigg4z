#pragma once
#include <cmath>

struct Vec2 {
    float x = 0.f, y = 0.f;
};

struct Vec3 {
    float x = 0.f, y = 0.f, z = 0.f;
    Vec3 operator+(const Vec3& o) const { return { x + o.x, y + o.y, z + o.z }; }
    Vec3 operator-(const Vec3& o) const { return { x - o.x, y - o.y, z - o.z }; }
    Vec3 operator*(float s) const { return { x * s, y * s, z * s }; }
    Vec3 operator/(float s) const { return { x / s, y / s, z / s }; }
    float dot(const Vec3& o) const { return x * o.x + y * o.y + z * o.z; }
    float length() const { return std::sqrt(dot(*this)); }
};

struct Mat4 {
    float m[4][4]{};
};

inline constexpr float kDeg2Rad = 0.017453292519943295f;

inline Vec3 cross(const Vec3& a, const Vec3& b) {
    return { a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x };
}

// CS2 view matrix: row-major, translation in row 3.
inline bool world_to_screen(const Mat4& v, const Vec3& p, Vec2& out, float w, float h) {
    const float cw = v.m[3][0] * p.x + v.m[3][1] * p.y + v.m[3][2] * p.z + v.m[3][3];
    if (cw < 0.001f) return false;

    const float x = (v.m[0][0] * p.x + v.m[0][1] * p.y + v.m[0][2] * p.z + v.m[0][3]) / cw;
    const float y = (v.m[1][0] * p.x + v.m[1][1] * p.y + v.m[1][2] * p.z + v.m[1][3]) / cw;

    out.x = (w * 0.5f) + (x * w * 0.5f);
    out.y = (h * 0.5f) - (y * h * 0.5f);
    return true;
}

// Projection from the pawn's own eye and eye angles. Needs no dwViewMatrix, so
// it survives a patch that moves that anchor.
//
// fov is the engine's field of view in degrees, 4:3 horizontal - 90 normal, ~40
// for the first scope level, ~10 for the second. The tangent is what actually
// scales the screen, so this is not "zoom cosmetics": getting it wrong makes a
// scoped target keep its unscoped size. tan(vfov/2) = tan(hfov/2) / (4/3), and
// widescreen widens horizontally - the usual Source Hor+ behaviour.
inline bool project_euler(const Vec3& eye, const Vec3& ang, const Vec3& p, Vec2& out,
                          float w, float h, float fov = 90.f) {
    if (w <= 0.f || h <= 0.f) return false;

    const float pr = ang.x * kDeg2Rad;
    const float yr = ang.y * kDeg2Rad;
    const float cp = std::cos(pr), sp = std::sin(pr);
    const float cy = std::cos(yr), sy = std::sin(yr);

    const Vec3 fwd{ cp * cy, cp * sy, -sp };
    const Vec3 right{ sy, -cy, 0.f };
    const Vec3 up = cross(right, fwd);

    const Vec3 d = p - eye;
    const float depth = d.dot(fwd);
    if (!(depth > 0.01f)) return false;

    // A malformed fov would divide the screen by a near-zero tangent and fling
    // boxes to infinity; anything outside the engine's own range is a bad read,
    // not a zoom.
    const float f = (fov > 1.f && fov < 179.f) ? fov : 90.f;
    const float tan_h = std::tan(f * kDeg2Rad * 0.5f);
    const float tv = tan_h * 0.75f;
    const float th = tv * (w / h);

    out.x = w * 0.5f * (1.f + (d.dot(right) / depth) / th);
    out.y = h * 0.5f * (1.f - (d.dot(up) / depth) / tv);
    return true;
}

// One camera for every consumer: uses the real matrix when it validates, falls
// back to the eye-angle projection when the anchor is stale or unreadable.
struct Cam {
    Vec3 eye{};
    Vec3 angles{};
    Vec3 raw_angles{};   // m_angEyeAngles before punch compensation
    Vec3 punch{};        // aim punch the angles were corrected with
    float fov = 90.f;   // 4:3 horizontal degrees; the scope changes this
    bool use_matrix = false;
    Mat4 vm{};

    bool project(const Vec3& p, Vec2& out, float w, float h) const {
        if (use_matrix) return world_to_screen(vm, p, out, w, h);
        return project_euler(eye, angles, p, out, w, h, fov);
    }
};

// A matrix is only worth using if it puts a point straight ahead of the camera at
// screen centre AND spreads a sideways point across the screen. The centre test
// must sample in front, not at the eye: at the eye the homogeneous divide is zero
// for any real projection matrix. Sampling the eye also accepts the all-zero 4x4,
// which maps every point to centre - that put every box on one pixel and made
// every target "closest to crosshair".
inline bool matrix_validates(const Mat4& vm, const Vec3& eye, const Vec3& angles, float w, float h) {
    const float pr = angles.x * kDeg2Rad;
    const float yr = angles.y * kDeg2Rad;
    const Vec3 fwd{ std::cos(pr) * std::cos(yr), std::cos(pr) * std::sin(yr), -std::sin(pr) };

    float hl = std::sqrt(fwd.x * fwd.x + fwd.y * fwd.y);
    if (hl < 0.001f) hl = 0.001f;
    const Vec3 right{ fwd.y / hl, -fwd.x / hl, 0.f };

    const Vec3 ahead = eye + fwd * 100.f;

    Vec2 o{};
    if (!world_to_screen(vm, ahead, o, w, h)) return false;
    if (std::fabs(o.x - w * 0.5f) >= 12.f || std::fabs(o.y - h * 0.5f) >= 12.f) return false;

    Vec2 side{};
    if (!world_to_screen(vm, ahead + right * 60.f, side, w, h)) return false;
    const float spread = std::fabs(side.x - o.x);
    if (!(spread > 6.f && spread < w)) return false;

    Vec2 up{};
    if (!world_to_screen(vm, ahead + Vec3{ 0.f, 0.f, 60.f }, up, w, h)) return false;
    return up.y < o.y - 2.f;
}

// Source pitch convention: positive points down.
inline Vec3 angles_from_dir(const Vec3& d) {
    const float hyp = std::sqrt(d.x * d.x + d.y * d.y);
    return { std::atan2(-d.z, hyp) * 57.29577951308232f,
             std::atan2(d.y, d.x) * 57.29577951308232f,
             0.f };
}

inline float normalize_deg(float a) {
    while (a > 180.f)  a -= 360.f;
    while (a < -180.f) a += 360.f;
    return a;
}

inline float dist_units(const Vec3& a, const Vec3& b) { return (a - b).length(); }

// 1 hammer unit = 0.01905 m
inline float units_to_metres(float u) { return u * 0.01905f; }
