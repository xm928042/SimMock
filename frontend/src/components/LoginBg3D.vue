<template>
  <!-- 登录页 3D 背景：一块铺满视口的 WebGL 画布，纯装饰、不接收指针事件。
       不支持 WebGL2 / 创建失败时组件不渲染任何可见内容（画布隐藏），
       登录页回落到原有的 CSS 渐变 + 2D 星尘层。 -->
  <canvas ref="cv" class="login-bg3d" :class="{ ready }" aria-hidden="true" />
</template>

<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'

/**
 * 登录页 3D 背景场景（无第三方依赖，手写 WebGL2）
 *
 * 构图（由远及近）：
 *   1. 全屏渐变星云：135° 靛蓝→紫底 + 两团缓慢漂移的辉光 + 暗角 + 抖动去色带；
 *   2. 透视地面网格：地平线在画面中下部，网格向远处收束，远处雾化淡出；
 *   3. 右侧 3D 接口球：斐波那契球面节点 + 大圆弧连边 + 两条轨道环，
 *      青色"请求包"沿连边飞行（模拟 mock 命中流量）；
 *   4. 左侧线框二十面体：反向慢转，与右侧球体平衡；
 *   5. 全场景 3D 尘埃：近大远小、随深度雾化、轻微闪烁。
 *
 * 交互：鼠标移动带来相机视差（平滑跟随）；「减弱动态效果」时只渲染一帧静态画面。
 * 性能：DPR 上限 1.6；页面不可见时停掉 rAF；所有光效走加法混合，不做深度测试。
 * 配色沿用登录页原有靛蓝/紫系（#6366F1 / #8B5CF6 / #C7D2FE），青色仅作流量点缀。
 */

type Vec3 = [number, number, number]
type M4 = Float32Array

const FOV = (50 * Math.PI) / 180
const NEAR = 0.1
const FAR = 90
const EYE: Vec3 = [0, 1.05, 4.8]
const TARGET: Vec3 = [0, 0.25, -0.6]
const FLOOR_Y = -1.55

const GLOBE: Vec3 = [4.4, 0.45, -1.8]
const GLOBE_R = 1.85
const POLY: Vec3 = [-3.9, 0.55, -2.6]
const POLY_R = 1.05

const COL = {
  indigo: [0.4, 0.43, 0.98] as Vec3,
  violet: [0.62, 0.5, 1] as Vec3,
  cyan: [0.36, 0.86, 1] as Vec3,
  pale: [0.72, 0.78, 1] as Vec3,
  white: [0.92, 0.95, 1] as Vec3,
}

// 顶点布局：pos(3) color(3) alpha(1) size(1)
const STRIDE = 8
const POINT_TRAIL = 5

// ===== 矩阵（列主序，够用即可，不引第三方库）=====
function identity(out: M4): M4 {
  out.fill(0)
  out[0] = out[5] = out[10] = out[15] = 1
  return out
}
function perspective(out: M4, fovy: number, aspect: number, near: number, far: number): M4 {
  const f = 1 / Math.tan(fovy / 2)
  out.fill(0)
  out[0] = f / aspect
  out[5] = f
  out[10] = (far + near) / (near - far)
  out[11] = -1
  out[14] = (2 * far * near) / (near - far)
  return out
}
function lookAt(out: M4, eye: Vec3, target: Vec3): M4 {
  let zx = eye[0] - target[0]
  let zy = eye[1] - target[1]
  let zz = eye[2] - target[2]
  const zl = Math.hypot(zx, zy, zz) || 1
  zx /= zl
  zy /= zl
  zz /= zl
  // x = up × z，up = (0,1,0)
  let xx = zz
  let xy = 0
  let xz = -zx
  const xl = Math.hypot(xx, xy, xz) || 1
  xx /= xl
  xy /= xl
  xz /= xl
  // y = z × x
  const yx = zy * xz - zz * xy
  const yy = zz * xx - zx * xz
  const yz = zx * xy - zy * xx
  // 列主序存储：旋转矩阵的行是相机基向量 x/y/z（与 gl-matrix 一致），
  // 平移列是 -dot(basis, eye)。若把基向量按列写会得到转置矩阵，相机朝向整体反掉。
  out[0] = xx; out[1] = yx; out[2] = zx; out[3] = 0
  out[4] = xy; out[5] = yy; out[6] = zy; out[7] = 0
  out[8] = xz; out[9] = yz; out[10] = zz; out[11] = 0
  out[12] = -(xx * eye[0] + xy * eye[1] + xz * eye[2])
  out[13] = -(yx * eye[0] + yy * eye[1] + yz * eye[2])
  out[14] = -(zx * eye[0] + zy * eye[1] + zz * eye[2])
  out[15] = 1
  return out
}
/** 列主序 A*B。注意 out 不能与 a/b 是同一个 buffer（就地写会覆盖尚未读取的元素）。 */
function multiply(out: M4, a: M4, b: M4): M4 {
  for (let i = 0; i < 4; i++) {
    for (let j = 0; j < 4; j++) {
      let s = 0
      for (let k = 0; k < 4; k++) s += a[k * 4 + j] * b[i * 4 + k]
      out[i * 4 + j] = s
    }
  }
  return out
}
function translate(out: M4, v: Vec3): M4 {
  identity(out)
  out[12] = v[0]
  out[13] = v[1]
  out[14] = v[2]
  return out
}
function rotX(out: M4, rad: number): M4 {
  const c = Math.cos(rad)
  const s = Math.sin(rad)
  identity(out)
  out[5] = c
  out[6] = s
  out[9] = -s
  out[10] = c
  return out
}
function rotY(out: M4, rad: number): M4 {
  const c = Math.cos(rad)
  const s = Math.sin(rad)
  identity(out)
  out[0] = c
  out[2] = -s
  out[8] = s
  out[10] = c
  return out
}
function transformPoint(m: M4, p: Vec3): Vec3 {
  const x = m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12]
  const y = m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13]
  const z = m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14]
  const w = m[3] * p[0] + m[7] * p[1] + m[11] * p[2] + m[15]
  return [x / w, y / w, z / w]
}

// ===== 几何构建 =====
function cross(a: Vec3, b: Vec3): Vec3 {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}

class MeshBuilder {
  v: number[] = []

  private vert(p: Vec3, c: Vec3, a: number, size: number) {
    this.v.push(p[0], p[1], p[2], c[0], c[1], c[2], a, size)
  }

  point(p: Vec3, size: number, color: Vec3, alpha: number) {
    this.vert(p, color, alpha, size)
  }

  /** 把线段 a→b 扩成一条面向相机的世界空间细带（2 个三角形），避免 gl.LINES 在
   *  HiDPI 下只有 1 设备像素、细到看不见。 */
  ribbon(a: Vec3, b: Vec3, width: number, color: Vec3, alpha: number) {
    const d: Vec3 = [b[0] - a[0], b[1] - a[1], b[2] - a[2]]
    const len = Math.hypot(d[0], d[1], d[2])
    if (len < 1e-6) return
    const mid: Vec3 = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2]
    const view: Vec3 = [mid[0] - EYE[0], mid[1] - EYE[1], mid[2] - EYE[2]]
    const vlen = Math.hypot(view[0], view[1], view[2]) || 1
    const s = cross(d, view)
    const sl = Math.hypot(s[0], s[1], s[2])
    // 边与视线夹角过小时 cross 趋近零，side 方向数值不稳定（宽度本身不变）；
    // 这种边投影近似一个点，直接跳过。
    if (sl / (len * vlen) < 0.08) return
    const hx = (s[0] / sl) * (width / 2)
    const hy = (s[1] / sl) * (width / 2)
    const hz = (s[2] / sl) * (width / 2)
    const a1: Vec3 = [a[0] - hx, a[1] - hy, a[2] - hz]
    const a2: Vec3 = [a[0] + hx, a[1] + hy, a[2] + hz]
    const b1: Vec3 = [b[0] - hx, b[1] - hy, b[2] - hz]
    const b2: Vec3 = [b[0] + hx, b[1] + hy, b[2] + hz]
    this.vert(a1, color, alpha, 0)
    this.vert(a2, color, alpha, 0)
    this.vert(b2, color, alpha, 0)
    this.vert(a1, color, alpha, 0)
    this.vert(b2, color, alpha, 0)
    this.vert(b1, color, alpha, 0)
  }

  buffer(): Float32Array {
    return new Float32Array(this.v)
  }
}

/** 透视地面：xz 平面上的网格，每条线切成小段，便于按距离做淡出。 */
function buildFloor(): Float32Array {
  const b = new MeshBuilder()
  // 起点取 1.25 的整数倍，保证 x=0 / z=0 两条轴线真的落在网格上
  const halfX = 13.75
  const zStart = -23.75
  const zEnd = 7
  const step = 1.25
  const seg = 1.25
  const fade = (x: number, z: number) => {
    const d = Math.hypot(x, z + 4)
    return Math.max(0, 1 - d / 20)
  }
  // 沿 z 方向的线（x 固定）
  for (let x = -halfX; x <= halfX + 1e-6; x += step) {
    const axis = Math.abs(x) < 1e-6
    const col = COL.indigo
    const base = axis ? 0.2 : 0.18
    for (let z = zStart; z < zEnd; z += seg) {
      const a = base * fade(x, z)
      if (a < 0.012) continue
      b.ribbon([x, FLOOR_Y, z], [x, FLOOR_Y, z + seg], axis ? 0.016 : 0.014, col, a)
    }
  }
  // 沿 x 方向的线（z 固定）
  for (let z = zStart; z <= zEnd + 1e-6; z += step) {
    const axis = Math.abs(z) < 1e-6
    const col = COL.indigo
    const base = axis ? 0.15 : 0.13
    for (let x = -halfX; x < halfX; x += seg) {
      const a = base * fade(x, z)
      if (a < 0.012) continue
      b.ribbon([x, FLOOR_Y, z], [x + seg, FLOOR_Y, z], axis ? 0.014 : 0.013, col, a)
    }
  }
  return b.buffer()
}

/** 全场景尘埃：给画面以纵深与视差。 */
function buildDust(): Float32Array {
  const b = new MeshBuilder()
  const n = 340
  for (let i = 0; i < n; i++) {
    const x = (Math.random() - 0.5) * 30
    const y = -2 + Math.random() * 9
    const z = -18 + Math.random() * 22
    const near = Math.max(0, 1 - Math.hypot(x, y - 1, z) / 18)
    const c = Math.random() < 0.22 ? COL.violet : COL.pale
    b.point([x, y, z], 0.02 + Math.random() * 0.035, c, 0.12 + near * 0.32)
  }
  return b.buffer()
}

function fibSphere(n: number): Vec3[] {
  const pts: Vec3[] = []
  const ga = Math.PI * (3 - Math.sqrt(5))
  for (let i = 0; i < n; i++) {
    const y = 1 - (i / (n - 1)) * 2
    const r = Math.sqrt(Math.max(0, 1 - y * y))
    const th = ga * i
    pts.push([Math.cos(th) * r, y, Math.sin(th) * r])
  }
  return pts
}
function normalize(v: Vec3): Vec3 {
  const l = Math.hypot(v[0], v[1], v[2]) || 1
  return [v[0] / l, v[1] / l, v[2] / l]
}
function slerp(a: Vec3, b: Vec3, t: number): Vec3 {
  let dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
  dot = Math.max(-1, Math.min(1, dot))
  const omega = Math.acos(dot)
  if (omega < 1e-4) {
    return normalize([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t])
  }
  const so = Math.sin(omega)
  const ka = Math.sin((1 - t) * omega) / so
  const kb = Math.sin(t * omega) / so
  return [a[0] * ka + b[0] * kb, a[1] * ka + b[1] * kb, a[2] * ka + b[2] * kb]
}

interface GlobeGeo {
  nodes: Float32Array
  edges: Float32Array
  rings: Float32Array
  pairs: Array<[Vec3, Vec3]>
}

/** 右侧"接口球"：球面节点 + 大圆弧连边 + 轨道环。几何在球心为原点的局部坐标里。 */
function buildGlobe(): GlobeGeo {
  const n = 150
  const unit = fibSphere(n)
  const pts = unit.map<Vec3>((p) => [p[0] * GLOBE_R, p[1] * GLOBE_R, p[2] * GLOBE_R])

  const nodeB = new MeshBuilder()
  pts.forEach((p, i) => {
    const hot = i % 11 === 0
    nodeB.point(p, hot ? 0.1 : 0.055, hot ? COL.cyan : COL.pale, hot ? 0.95 : 0.62)
  })

  // 连边：角距小于阈值即连，弧线用 slerp 细分
  const edgeB = new MeshBuilder()
  const pairs: Array<[Vec3, Vec3]> = []
  const thresh = 0.3
  const SEG = 14
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      const d = unit[i][0] * unit[j][0] + unit[i][1] * unit[j][1] + unit[i][2] * unit[j][2]
      if (d < Math.cos(thresh)) continue
      pairs.push([unit[i], unit[j]])
      let prev: Vec3 | null = null
      for (let s = 0; s <= SEG; s++) {
        const q = slerp(unit[i], unit[j], s / SEG)
        const cur: Vec3 = [q[0] * GLOBE_R, q[1] * GLOBE_R, q[2] * GLOBE_R]
        if (prev) edgeB.ribbon(prev, cur, 0.013, COL.indigo, 0.22)
        prev = cur
      }
    }
  }

  // 轨道环：两条完整环 + 一条虚线环，轻微倾斜，制造陀螺仪式层次
  const ringB = new MeshBuilder()
  const ringDefs: Array<{ tilt: number; yaw: number; radius: number; col: Vec3; alpha: number; dashed: boolean }> = [
    { tilt: 0.35, yaw: 0.5, radius: GLOBE_R * 1.28, col: COL.violet, alpha: 0.34, dashed: false },
    { tilt: -0.55, yaw: 1.9, radius: GLOBE_R * 1.18, col: COL.cyan, alpha: 0.22, dashed: false },
    { tilt: 1.15, yaw: 0.2, radius: GLOBE_R * 1.36, col: COL.pale, alpha: 0.2, dashed: true },
  ]
  for (const def of ringDefs) {
    const N = 96
    const ring: Vec3[] = []
    for (let i = 0; i < N; i++) {
      const a = (i / N) * Math.PI * 2
      const local: Vec3 = [Math.cos(a) * def.radius, 0, Math.sin(a) * def.radius]
      // 先绕 x 倾斜，再绕 y 偏航
      const cy = Math.cos(def.yaw)
      const sy = Math.sin(def.yaw)
      const ct = Math.cos(def.tilt)
      const st = Math.sin(def.tilt)
      const y1 = local[1] * ct - local[2] * st
      const z1 = local[1] * st + local[2] * ct
      ring.push([local[0] * cy + z1 * sy, y1, -local[0] * sy + z1 * cy])
    }
    for (let i = 0; i < N; i++) {
      if (def.dashed && i % 2 === 1) continue
      ringB.ribbon(ring[i], ring[(i + 1) % N], 0.012, def.col, def.alpha)
    }
  }

  return { nodes: nodeB.buffer(), edges: edgeB.buffer(), rings: ringB.buffer(), pairs }
}

/** 左侧线框二十面体。顶点与棱分两个 mesh，避免 POINTS/TRIANGLES 混画时
 *  顶点被 TRIANGLES 模式连成大片三角形。 */
function buildPolyhedron(): { lines: Float32Array; points: Float32Array } {
  const t = (1 + Math.sqrt(5)) / 2
  const raw: Vec3[] = [
    [-1, t, 0], [1, t, 0], [-1, -t, 0], [1, -t, 0],
    [0, -1, t], [0, 1, t], [0, -1, -t], [0, 1, -t],
    [t, 0, -1], [t, 0, 1], [-t, 0, -1], [-t, 0, 1],
  ]
  const verts = raw.map<Vec3>((v) => {
    const p = normalize(v)
    return [p[0] * POLY_R, p[1] * POLY_R, p[2] * POLY_R]
  })
  const lineB = new MeshBuilder()
  const pointB = new MeshBuilder()
  verts.forEach((p) => pointB.point(p, 0.075, COL.violet, 0.75))
  for (let i = 0; i < verts.length; i++) {
    for (let j = i + 1; j < verts.length; j++) {
      const d = Math.hypot(
        verts[i][0] - verts[j][0],
        verts[i][1] - verts[j][1],
        verts[i][2] - verts[j][2],
      )
      // 二十面体棱长 = 1.104 * POLY_R，非棱距离 ≥ 1.7 * POLY_R
      if (d < POLY_R * 1.12) lineB.ribbon(verts[i], verts[j], 0.011, COL.violet, 0.32)
    }
  }
  return { lines: lineB.buffer(), points: pointB.buffer() }
}

// ===== 着色器 =====
// GLSL 源码里的中文是**着色器注释**（写给读代码的人），不是界面文案，不进 locale 目录。
const BG_VS = `#version 300 es
layout(location = 0) in vec2 aPos;
out vec2 vUv;
void main() {
  vUv = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}`

const BG_FS = `#version 300 es
precision highp float;
in vec2 vUv;
uniform float uTime;
out vec4 fragColor;

float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}
float orb(vec2 uv, vec2 c, vec2 r) {
  vec2 d = (uv - c) / r;
  return exp(-dot(d, d) * 2.6);
}
void main() {
  vec2 uv = vUv;
  // 135° 基础渐变：#0f172a → #1e1b4b → #312e81
  float g = clamp(uv.x * 0.45 + (1.0 - uv.y) * 0.55, 0.0, 1.0);
  vec3 c = mix(vec3(0.043, 0.063, 0.125), vec3(0.094, 0.086, 0.255), smoothstep(0.0, 0.62, g));
  c = mix(c, vec3(0.157, 0.145, 0.42), smoothstep(0.6, 1.0, g));
  // 两团缓慢漂移的辉光（左上靛蓝 / 右下紫），与旧版 2D 呼吸辉光同色系
  vec2 o1 = vec2(0.2 + 0.035 * sin(uTime * 0.11), 0.74 + 0.03 * cos(uTime * 0.09));
  vec2 o2 = vec2(0.84 + 0.03 * cos(uTime * 0.07), 0.22 + 0.035 * sin(uTime * 0.1));
  c += vec3(0.36, 0.38, 0.95) * orb(uv, o1, vec2(0.5, 0.55)) * 0.17;
  c += vec3(0.55, 0.36, 0.98) * orb(uv, o2, vec2(0.45, 0.5)) * 0.14;
  c += vec3(0.2, 0.4, 0.8) * orb(uv, vec2(0.5, -0.12), vec2(0.95, 0.34)) * 0.07;
  // 暗角
  c *= 1.0 - 0.3 * smoothstep(0.35, 1.05, length((uv - 0.5) * vec2(1.15, 1.0)));
  // 抖动，压住大面积渐变的色带
  c += (hash(gl_FragCoord.xy) - 0.5) * 0.006;
  fragColor = vec4(c, 1.0);
}`

const WORLD_VS = `#version 300 es
precision highp float;
layout(location = 0) in vec3 aPos;
layout(location = 1) in vec3 aColor;
layout(location = 2) in float aAlpha;
layout(location = 3) in float aSize;
uniform mat4 uMVP;
uniform float uPxPerUnit;
uniform float uTime;
uniform float uSway;
out vec3 vColor;
out float vAlpha;
out float vFog;
void main() {
  vec3 p = aPos;
  if (uSway > 0.0) {
    p.x += sin(uTime * 0.25 + aPos.z * 0.35 + aPos.y) * uSway;
    p.z += cos(uTime * 0.21 + aPos.x * 0.3) * uSway;
  }
  vec4 clip = uMVP * vec4(p, 1.0);
  gl_Position = clip;
  float tw = 0.72 + 0.28 * sin(uTime * 1.6 + aPos.x * 2.1 + aPos.y * 1.7);
  gl_PointSize = min(aSize * uPxPerUnit / max(clip.w, 0.001) * tw, 64.0);
  vColor = aColor;
  vAlpha = aAlpha;
  vFog = exp(-max(0.0, clip.w - 5.0) * 0.045);
}`

const POINT_FS = `#version 300 es
precision mediump float;
in vec3 vColor;
in float vAlpha;
in float vFog;
out vec4 fragColor;
void main() {
  vec2 d = gl_PointCoord - vec2(0.5);
  float r = length(d) * 2.0;
  // edge0 < edge1 才符合 GLSL ES 3.00 定义（反序属未定义行为）
  float a = 1.0 - smoothstep(0.05, 1.0, r);
  fragColor = vec4(vColor, vAlpha * vFog * a * a);
}`

const LINE_FS = `#version 300 es
precision mediump float;
in vec3 vColor;
in float vAlpha;
in float vFog;
out vec4 fragColor;
void main() {
  fragColor = vec4(vColor, vAlpha * vFog);
}`

const GLOW_VS = `#version 300 es
layout(location = 0) in vec2 aPos;
out vec2 vUv;
void main() {
  vUv = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}`

const GLOW_FS = `#version 300 es
precision mediump float;
in vec2 vUv;
uniform vec2 uCenter;
uniform vec2 uRadius;
uniform vec3 uColor;
uniform float uAlpha;
out vec4 fragColor;
void main() {
  vec2 p = vUv * 2.0 - 1.0;
  vec2 d = (p - uCenter) / max(uRadius, vec2(0.001));
  float a = exp(-dot(d, d) * 2.0) * uAlpha;
  fragColor = vec4(uColor, a);
}`

interface Mesh {
  vao: WebGLVertexArrayObject
  count: number
  buffer: WebGLBuffer
  capacity: number
}

interface Scene {
  start(): void
  stop(): void
  dispose(): void
}

function compileShader(gl: WebGL2RenderingContext, type: number, src: string): WebGLShader {
  const sh = gl.createShader(type)
  if (!sh) throw new Error('createShader failed')
  gl.shaderSource(sh, src)
  gl.compileShader(sh)
  if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
    const log = gl.getShaderInfoLog(sh) || 'shader compile failed'
    gl.deleteShader(sh)
    throw new Error(log)
  }
  return sh
}

interface Program {
  program: WebGLProgram
  u: Record<string, WebGLUniformLocation>
}

function createProgram(
  gl: WebGL2RenderingContext,
  vsSrc: string,
  fsSrc: string,
  uniformNames: string[],
): Program {
  const vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc)
  let fs: WebGLShader
  try {
    fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc)
  } catch (err) {
    gl.deleteShader(vs)
    throw err
  }
  const program = gl.createProgram()
  if (!program) throw new Error('createProgram failed')
  gl.attachShader(program, vs)
  gl.attachShader(program, fs)
  gl.linkProgram(program)
  gl.deleteShader(vs)
  gl.deleteShader(fs)
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    const log = gl.getProgramInfoLog(program) || 'program link failed'
    gl.deleteProgram(program)
    throw new Error(log)
  }
  const u: Record<string, WebGLUniformLocation> = {}
  for (const name of uniformNames) {
    const loc = gl.getUniformLocation(program, name)
    if (loc) u[name] = loc
  }
  return { program, u }
}

function createScene(canvas: HTMLCanvasElement): Scene | null {
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  const ctx = canvas.getContext('webgl2', {
    alpha: false,
    antialias: true,
    depth: false,
    stencil: false,
    premultipliedAlpha: false,
    // 静态模式只画一帧，保留绘图缓冲，避免窗口重绘/切回标签页后画布变黑
    preserveDrawingBuffer: reducedMotion,
    powerPreference: 'low-power',
  })
  if (!ctx) return null
  const gl: WebGL2RenderingContext = ctx

  // 初始化失败直接抛错：调用方会 loseContext 回收已分配的 program/VAO/buffer
  const bg = createProgram(gl, BG_VS, BG_FS, ['uTime'])
  const pointProg = createProgram(gl, WORLD_VS, POINT_FS, ['uMVP', 'uPxPerUnit', 'uTime', 'uSway'])
  const lineProg = createProgram(gl, WORLD_VS, LINE_FS, ['uMVP', 'uPxPerUnit', 'uTime', 'uSway'])
  const glowProg = createProgram(gl, GLOW_VS, GLOW_FS, ['uCenter', 'uRadius', 'uColor', 'uAlpha'])

  const mkMesh = (data: Float32Array, dynamic = false): Mesh => {
    const vao = gl.createVertexArray()
    const buffer = gl.createBuffer()
    if (!vao || !buffer) throw new Error('buffer alloc failed')
    gl.bindVertexArray(vao)
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer)
    gl.bufferData(gl.ARRAY_BUFFER, data, dynamic ? gl.DYNAMIC_DRAW : gl.STATIC_DRAW)
    const stride = STRIDE * 4
    gl.enableVertexAttribArray(0)
    gl.vertexAttribPointer(0, 3, gl.FLOAT, false, stride, 0)
    gl.enableVertexAttribArray(1)
    gl.vertexAttribPointer(1, 3, gl.FLOAT, false, stride, 12)
    gl.enableVertexAttribArray(2)
    gl.vertexAttribPointer(2, 1, gl.FLOAT, false, stride, 24)
    gl.enableVertexAttribArray(3)
    gl.vertexAttribPointer(3, 1, gl.FLOAT, false, stride, 28)
    gl.bindVertexArray(null)
    return { vao, count: data.length / STRIDE, buffer, capacity: data.length }
  }

  // 全屏三角形（背景）与光晕 quad
  const bgVao = gl.createVertexArray()
  const bgBuf = gl.createBuffer()
  if (!bgVao || !bgBuf) throw new Error('bg vao alloc failed')
  gl.bindVertexArray(bgVao)
  gl.bindBuffer(gl.ARRAY_BUFFER, bgBuf)
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW)
  gl.enableVertexAttribArray(0)
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
  gl.bindVertexArray(null)

  const quadVao = gl.createVertexArray()
  const quadBuf = gl.createBuffer()
  if (!quadVao || !quadBuf) throw new Error('glow vao alloc failed')
  gl.bindVertexArray(quadVao)
  gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf)
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW)
  gl.enableVertexAttribArray(0)
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0)
  gl.bindVertexArray(null)

  const floorMesh = mkMesh(buildFloor())
  const dustMesh = mkMesh(buildDust())
  const globe = buildGlobe()
  const globeEdges = mkMesh(globe.edges)
  const globeNodes = mkMesh(globe.nodes)
  const globeRings = mkMesh(globe.rings)
  const poly = buildPolyhedron()
  const polyLines = mkMesh(poly.lines)
  const polyPoints = mkMesh(poly.points)

  // 请求包：沿球的连边飞行的青色光点，带短拖尾
  interface Packet {
    a: Vec3
    b: Vec3
    t: number
    speed: number
  }
  const packets: Packet[] = []
  const packetCount = 26
  const fallbackPair: [Vec3, Vec3] = [[1, 0, 0], [0, 1, 0]]
  for (let i = 0; i < packetCount; i++) {
    const pair = globe.pairs[Math.floor(Math.random() * globe.pairs.length)] ?? fallbackPair
    packets.push({ a: pair[0], b: pair[1], t: Math.random(), speed: 0.16 + Math.random() * 0.3 })
  }
  // 留 1 个 packet 的余量，避免以后调 POINT_TRAIL / packetCount 时正好越界
  const packetCapacity = (packets.length + 1) * POINT_TRAIL * STRIDE
  const packetData = new Float32Array(packetCapacity)
  const packetMesh = mkMesh(new Float32Array(packetCapacity), true)

  // ===== 相机与矩阵 =====
  const proj = new Float32Array(16)
  const view = new Float32Array(16)
  const viewProj = new Float32Array(16)
  const modelGlobe = new Float32Array(16)
  const modelPoly = new Float32Array(16)
  const mTrans = new Float32Array(16)
  const ident = identity(new Float32Array(16))
  const tmpA = new Float32Array(16)
  const tmpB = new Float32Array(16)
  const mvp = new Float32Array(16)

  let w = 0
  let h = 0
  let dpr = 1
  let aspect = 1
  let pxPerUnit = 900
  let raf = 0
  let running = false
  let last = 0
  let time = 0
  let disposed = false
  let contextLost = false
  let reduced = reducedMotion
  const reducedMq = window.matchMedia('(prefers-reduced-motion: reduce)')
  // 窄屏是白底单栏布局（见 LoginView 的 @media (max-width: 820px)），
  // 深色 3D 场景会和白色页面打架，这一档直接不渲染。
  const narrow = window.matchMedia('(max-width: 820px)')

  // 鼠标视差：目标值来自事件，实际值平滑跟随
  const mouse = { tx: 0, ty: 0, x: 0, y: 0 }
  const onPointer = (e: PointerEvent) => {
    mouse.tx = (e.clientX / Math.max(1, w)) * 2 - 1
    mouse.ty = (e.clientY / Math.max(1, h)) * 2 - 1
  }

  function resize() {
    const nextDpr = Math.min(window.devicePixelRatio || 1, 1.6)
    const nw = Math.max(1, Math.round(window.innerWidth))
    const nh = Math.max(1, Math.round(window.innerHeight))
    if (nw === w && nh === h && nextDpr === dpr) return false
    w = nw
    h = nh
    dpr = nextDpr
    canvas.width = Math.round(w * dpr)
    canvas.height = Math.round(h * dpr)
    gl.viewport(0, 0, canvas.width, canvas.height)
    aspect = w / h
    pxPerUnit = canvas.height / (2 * Math.tan(FOV / 2))
    return true
  }

  function updatePackets(dt: number) {
    let n = 0
    for (const pk of packets) {
      pk.t += dt * pk.speed
      if (pk.t >= 1) {
        pk.t -= 1
        const pair = globe.pairs[Math.floor(Math.random() * globe.pairs.length)]
        if (pair) {
          pk.a = pair[0]
          pk.b = pair[1]
        }
      }
      for (let k = 0; k < POINT_TRAIL; k++) {
        const t = pk.t - k * 0.022
        if (t < 0) break
        const q = slerp(pk.a, pk.b, t)
        const f = 1 - k / POINT_TRAIL
        const o = n * STRIDE
        packetData[o] = q[0] * GLOBE_R * 1.015
        packetData[o + 1] = q[1] * GLOBE_R * 1.015
        packetData[o + 2] = q[2] * GLOBE_R * 1.015
        packetData[o + 3] = COL.cyan[0]
        packetData[o + 4] = COL.cyan[1]
        packetData[o + 5] = COL.cyan[2]
        packetData[o + 6] = 0.9 * f
        packetData[o + 7] = 0.05 + 0.045 * f
        n++
      }
    }
    packetMesh.count = n
    gl.bindBuffer(gl.ARRAY_BUFFER, packetMesh.buffer)
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, packetData.subarray(0, n * STRIDE))
  }

  /** 切到某个 world program，并把通用 uniform 一次设全（不依赖上一次设置的残留状态）。 */
  function useWorld(prog: Program, sway: number) {
    gl.useProgram(prog.program)
    gl.uniform1f(prog.u.uPxPerUnit ?? null, pxPerUnit)
    gl.uniform1f(prog.u.uTime ?? null, time)
    gl.uniform1f(prog.u.uSway ?? null, sway)
  }

  function drawWorld() {
    // 相机：鼠标视差 + 极慢呼吸
    const mx = mouse.x
    const my = mouse.y
    const eye: Vec3 = [
      EYE[0] + mx * 0.55,
      EYE[1] - my * 0.32 + Math.sin(time * 0.35) * 0.03,
      EYE[2],
    ]
    lookAt(view, eye, TARGET)
    perspective(proj, FOV, aspect, NEAR, FAR)
    multiply(viewProj, proj, view)

    // 球体：倾斜 + 自转（模型 = 平移 × 倾斜 × 自转）
    rotX(tmpA, 0.42)
    rotY(tmpB, time * 0.16)
    multiply(modelGlobe, tmpA, tmpB)
    translate(mTrans, GLOBE)
    multiply(tmpA, mTrans, modelGlobe)
    modelGlobe.set(tmpA)

    // 左侧多面体：反向慢转
    rotX(tmpA, -0.3)
    rotY(tmpB, -time * 0.24)
    multiply(modelPoly, tmpA, tmpB)
    translate(mTrans, POLY)
    multiply(tmpA, mTrans, modelPoly)
    modelPoly.set(tmpA)

    gl.enable(gl.BLEND)
    gl.blendFunc(gl.SRC_ALPHA, gl.ONE)

    // 1) 地面网格
    useWorld(lineProg, 0)
    multiply(mvp, viewProj, ident)
    gl.uniformMatrix4fv(lineProg.u.uMVP ?? null, false, mvp)
    gl.bindVertexArray(floorMesh.vao)
    gl.drawArrays(gl.TRIANGLES, 0, floorMesh.count)

    // 2) 尘埃（点精灵，轻微漂移 + 闪烁）
    useWorld(pointProg, 0.08)
    multiply(mvp, viewProj, ident)
    gl.uniformMatrix4fv(pointProg.u.uMVP ?? null, false, mvp)
    gl.bindVertexArray(dustMesh.vao)
    gl.drawArrays(gl.POINTS, 0, dustMesh.count)

    // 3) 球的连边 / 轨道环 / 节点
    useWorld(lineProg, 0)
    multiply(mvp, viewProj, modelGlobe)
    gl.uniformMatrix4fv(lineProg.u.uMVP ?? null, false, mvp)
    gl.bindVertexArray(globeEdges.vao)
    gl.drawArrays(gl.TRIANGLES, 0, globeEdges.count)
    gl.bindVertexArray(globeRings.vao)
    gl.drawArrays(gl.TRIANGLES, 0, globeRings.count)

    useWorld(pointProg, 0)
    multiply(mvp, viewProj, modelGlobe)
    gl.uniformMatrix4fv(pointProg.u.uMVP ?? null, false, mvp)
    gl.bindVertexArray(globeNodes.vao)
    gl.drawArrays(gl.POINTS, 0, globeNodes.count)
    if (packetMesh.count > 0) {
      gl.bindVertexArray(packetMesh.vao)
      gl.drawArrays(gl.POINTS, 0, packetMesh.count)
    }

    // 4) 左侧线框多面体
    useWorld(lineProg, 0)
    multiply(mvp, viewProj, modelPoly)
    gl.uniformMatrix4fv(lineProg.u.uMVP ?? null, false, mvp)
    gl.bindVertexArray(polyLines.vao)
    gl.drawArrays(gl.TRIANGLES, 0, polyLines.count)
    useWorld(pointProg, 0)
    gl.uniformMatrix4fv(pointProg.u.uMVP ?? null, false, mvp)
    gl.bindVertexArray(polyPoints.vao)
    gl.drawArrays(gl.POINTS, 0, polyPoints.count)

    // 5) 两团体积光晕：地平线冷光 + 球体背光
    gl.useProgram(glowProg.program)
    gl.bindVertexArray(quadVao)
    const horizon = 0.09 + 0.025 * Math.sin(time * 0.5)
    gl.uniform2f(glowProg.u.uCenter ?? null, 0, -0.62)
    gl.uniform2f(glowProg.u.uRadius ?? null, 1.35, 0.45)
    gl.uniform3f(glowProg.u.uColor ?? null, 0.3, 0.42, 0.95)
    gl.uniform1f(glowProg.u.uAlpha ?? null, horizon)
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)

    const gc = transformPoint(viewProj, GLOBE)
    gl.uniform2f(glowProg.u.uCenter ?? null, gc[0], gc[1])
    // NDC 的 x 按视口宽度归一化，半径要除以 aspect 才是屏幕上的正圆
    gl.uniform2f(glowProg.u.uRadius ?? null, 0.42 / Math.max(aspect, 0.2), 0.42)
    gl.uniform3f(glowProg.u.uColor ?? null, 0.55, 0.45, 1)
    gl.uniform1f(glowProg.u.uAlpha ?? null, 0.1 + 0.02 * Math.sin(time * 0.7))
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)

    gl.bindVertexArray(null)
  }

  function draw() {
    resize()
    // 鼠标平滑跟随（固定步长近似，不依赖 dt）
    mouse.x += (mouse.tx - mouse.x) * 0.06
    mouse.y += (mouse.ty - mouse.y) * 0.06

    gl.disable(gl.BLEND)
    gl.clearColor(0, 0, 0, 1)
    gl.clear(gl.COLOR_BUFFER_BIT)

    gl.useProgram(bg.program)
    gl.uniform1f(bg.u.uTime ?? null, time)
    gl.bindVertexArray(bgVao)
    gl.drawArrays(gl.TRIANGLES, 0, 3)

    drawWorld()
  }

  function frame(now: number) {
    if (disposed) return
    raf = requestAnimationFrame(frame)
    try {
      const dt = Math.min(now - last, 50)
      last = now
      time += dt * 0.001
      updatePackets(dt * 0.001)
      draw()
    } catch {
      // 真机偶发 GL/驱动异常：停掉循环并回落到 CSS 背景，避免每帧刷错
      stop()
      canvas.style.display = 'none'
    }
  }

  function start() {
    if (running || disposed || contextLost || narrow.matches) return
    if (reduced) {
      // 减弱动态效果：只画一帧静态画面，不跑 rAF；running 保持 false，
      // 这样运行中把系统切回「允许动画」时还能重新启动循环。
      resize()
      updatePackets(0)
      draw()
      return
    }
    running = true
    resize()
    last = performance.now()
    raf = requestAnimationFrame(frame)
  }

  function stop() {
    running = false
    cancelAnimationFrame(raf)
    raf = 0
  }

  function onVisibility() {
    if (document.hidden) stop()
    else start()
  }

  function onReducedChange() {
    reduced = reducedMq.matches
    if (reduced) {
      stop()
      updatePackets(0)
      draw()
    } else {
      start()
    }
  }

  function onResize() {
    if (!reduced || narrow.matches || contextLost) return
    // 静态模式没有 rAF，需要手动重绘
    resize()
    draw()
  }

  function onContextLost(e: Event) {
    e.preventDefault()
    contextLost = true
    stop()
    // 上下文丢失（GPU 重置等）后画布内容不可信，直接隐藏，
    // 让底层 CSS 渐变接管，避免留下一块黑屏。
    canvas.style.display = 'none'
  }

  window.addEventListener('pointermove', onPointer, { passive: true })
  window.addEventListener('resize', onResize)
  document.addEventListener('visibilitychange', onVisibility)
  reducedMq.addEventListener('change', onReducedChange)
  canvas.addEventListener('webglcontextlost', onContextLost)

  return {
    start,
    stop,
    dispose() {
      if (disposed) return
      disposed = true
      stop()
      window.removeEventListener('pointermove', onPointer)
      window.removeEventListener('resize', onResize)
      document.removeEventListener('visibilitychange', onVisibility)
      reducedMq.removeEventListener('change', onReducedChange)
      canvas.removeEventListener('webglcontextlost', onContextLost)
      gl.getExtension('WEBGL_lose_context')?.loseContext()
    },
  }
}

const cv = ref<HTMLCanvasElement | null>(null)
const ready = ref(false)
let scene: Scene | null = null
let unsupported = false
let fadedIn = false
// 与 LoginView 的 @media (max-width: 820px) 保持一致：窄屏是白底单栏，不创建 3D
const narrow = window.matchMedia('(max-width: 820px)')

/** 进入宽屏时确保场景在跑：没创建就创建，已创建（宽→窄→宽）就重新启动。 */
function ensureScene() {
  const el = cv.value
  if (!el || unsupported || narrow.matches) return
  if (scene) {
    scene.start()
    return
  }
  try {
    scene = createScene(el)
    if (!scene) {
      // 不支持 WebGL2：整块隐藏，登录页回落到 CSS 渐变背景
      unsupported = true
      el.style.display = 'none'
      return
    }
    scene.start()
    if (fadedIn) return
    fadedIn = true
    // 等首帧真正画完再淡入（CSS transition 见样式块），避免先透出一层黑底
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      ready.value = true
    } else {
      requestAnimationFrame(() => {
        ready.value = true
      })
    }
  } catch {
    // 初始化中途失败：隐藏画布并回收上下文，避免半初始化的 program/VAO 留在显存里。
    // 失败路径本身也可能再抛，包一层保证不再产生未捕获异常。
    unsupported = true
    el.style.display = 'none'
    try {
      el.getContext('webgl2')?.getExtension('WEBGL_lose_context')?.loseContext()
    } catch {
      /* 静默回落到 CSS 背景 */
    }
  }
}

function onNarrowChange() {
  if (narrow.matches) scene?.stop()
  else ensureScene()
}

onMounted(() => {
  ensureScene()
  narrow.addEventListener('change', onNarrowChange)
})

onBeforeUnmount(() => {
  narrow.removeEventListener('change', onNarrowChange)
  scene?.dispose()
  scene = null
})
</script>

<style scoped>
/* 铺满登录页、位于 2D 星尘层之下；不拦截任何指针事件 */
.login-bg3d {
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  left: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
  /* 首帧出来前先透出底层 CSS 渐变，再淡入 3D 场景，避免生硬弹出 */
  opacity: 0;
  transition: opacity 700ms ease;
}
.login-bg3d.ready {
  opacity: 1;
}
@media (prefers-reduced-motion: reduce) {
  .login-bg3d { transition: none; }
}
/* 窄屏登录页是白底单栏，3D 深色场景不参与 */
@media (max-width: 820px) {
  .login-bg3d { display: none; }
}
</style>
