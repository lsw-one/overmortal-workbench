"""GlassScene 半透明玻璃补丁：补丁着色器 + 运行时重写 + 悬停光效同步。

窗口背景由整窗背景 pass（替换库的 COPY_FRAG）绘制：页面纹理（extras 文案）叠在
「桌面捕获 uDesk × 色纱（uVeilCol/uVeilA = 白/深色 × 背景透明度）」之上；透镜内同样采样
桌面捕获并叠同一色纱。玻璃内外用同一份桌面纹理、同一次渲染，拖动时不再出现玻璃内
（采样帧）与玻璃外（DWM 实时透出）的帧时序错位。
桌面捕获：DXGI Desktop Duplication 的 D3D11 纹理经 WGL_NV_DX_interop2 直接给 GL 采样
（proto2 经 set_desk_d3d 推送，GPU 帧率随屏幕刷新），不可用时回退 CPU 截帧
（set_desk_frame 上传）。上层窗口遮挡矩形（set_desk_occlusion）在着色器里遮蔽对应区域；
模糊由着色器按 lodV 做 4/9 抽样（interop 纹理无 mipmap）。

库 lens.frag 把透镜内的玻璃体 alpha 硬编码为 1.0，这里生成一份补丁着色器：
  - LensData.p18.y（原先空闲）承载 uGlassAlpha，p18.z 承载 uBaseCut；
  - 透镜内按预乘语义输出 (gcol, ga)，经双源混合整体替换下方像素；
  - 液态/毛玻璃 uSurface=0（背景来自页面/桌面采样），纯亚克力保留 theme._GLASS_BASE 底色。
页面纹理仍拆两张：sharp（RGBA，extras 文案 + 透明底）与 refr（RGBA 半分辨率，uPage 采样）。
"""
from __future__ import annotations

import ctypes
import dataclasses
import math
import sys
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QCursor, QGuiApplication, QImage
from liquid_glass import GlassControl
from liquid_glass import runtime as RT
from liquid_glass.scene import GlassScene

from . import theme as T


def _app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


_ROOT = _app_root()  # 程序目录（_glass_shaders 与 proto2.py / exe 同级）


def _install_translucent_shaders() -> None:
    src_dir = Path(RT.__file__).resolve().parent
    frag = (src_dir / "lens.frag").read_text(encoding="utf-8")
    decl = "float uCornerStyle;\n"
    load = "  uCornerStyle = L.p18.x;\n"
    out_decl = "out vec4 outColor;\n"
    out_tail = "  outColor = max(col, vec4(0.0));\n"
    behind_old = "  vec4 behind = mix(outside, vec4(clamp(glass, vec3(0.0), vec3(1.0)), 1.0), mask);\n"
    rim_old = "    float rimW = max(uDevicePx * 1.1, 1.0);\n"
    rim_col_old = "    vec3 rimCol = mix(vec3(1.0, 1.0, 1.0), mix(vec3(0.82, 0.9, 1.08), vec3(1.2, 0.95, 0.78), smoothstep(0.1, -0.5, nx)), down * 0.6);\n"
    rim_tint_old = "    rimCol = mix(rimCol, vec3(0.12, 0.6, 1.2), mix(left, away, lean) * 0.85);\n"
    rim_band_old = "    glass += rimCol * ((smoothstep(rimW * 1.6, 0.0, abs(dist + rimW * 1.8)) * mix(right * right * exp(-ly * ly) * 0.9 + down * down * 0.2 + left * left * 0.55, facing * facing * 0.9 + away * away * 0.55, lean) * uRim) + (nz2 * nz2 * nz2) * mix(right, facing, lean) * 0.02);\n"
    top_old = "    vec3 topF = clamp(vec3(1.0) - vec3(1.0, 1.0, 0.72) * (smoothstep(0.75, -0.05, local.y / uHalf.y) * (nx * -0.12 + 1.0) * uTopRefl * 0.6 + 0.02), vec3(0.0), vec3(1.0));\n"
    glass_decl = "  vec3 glass = vec3(0.0);\n"
    cov_plain = "      glass = texel.xyz + vec3(1.0 - texel.w) * uSurface;\n"
    cov_back = "        glass += vec3(1.0 - (bk.a + texelG.w * (1.0 - bk.a))) * uSurface;\n"
    cov_disp = "        glass += vec3(1.0 - texelR.w, 1.0 - texelG.w, 1.0 - texelB.w) * uSurface;\n"
    page_decl = "uniform sampler2D uPage;\n"
    page_func = "vec4 samplePage(vec2 c, float lodV) {\n"
    page_fetch = "  return textureLod(uPage, puv, lodV);\n"
    for anchor in (
        decl, load, out_decl, out_tail, behind_old, rim_old, rim_col_old, rim_tint_old, rim_band_old, top_old,
        glass_decl, cov_plain, cov_back, cov_disp, page_decl, page_func, page_fetch,
    ):
        if anchor not in frag:
            raise RuntimeError("lens.frag 结构变化，半透明补丁需要更新")
    frag = frag.replace(decl, decl + "float uGlassAlpha;\nfloat uBaseCut;\n", 1)
    frag = frag.replace(
        page_decl,
        page_decl
        + "uniform sampler2D uDesk;\nuniform float uDeskOn;\n"
        + "uniform vec4 uDeskRect;\nuniform vec2 uDeskTexel;\nuniform vec4 uOccl[8];\nuniform int uOcclN;\n"
        + "uniform vec3 uVeilCol;\nuniform float uVeilA;\n",
        1,
    )
    # 桌面采样源：c 是控件局部归一化坐标（0..1 覆盖控件自身），先用 uPageRect 换算为画布（窗口）
    # 归一化坐标，再用 uDeskRect 映射到桌面纹理（DXGI interop 纹理或 CPU 回退帧）的 UV；
    # 命中上层窗口遮挡矩形时回退页面底色（返回 alpha=0）；模糊按 lodV 换算的像素半径在着色器内
    # 做 4/9 抽样（interop 纹理无法生成 mipmap）。采样结果统一叠色纱（mix 到 uVeilCol，uVeilA 不透明度）。
    frag = frag.replace(
        page_func,
        "vec4 deskVeil(vec3 c) {\n"
        "  return vec4(mix(c, uVeilCol, uVeilA), 1.0);\n"
        "}\n"
        "vec4 sampleDesk(vec2 c, float lodV) {\n"
        "  vec2 cc = vec2(mix(uPageRect.x, uPageRect.z, c.x), mix(uPageRect.y, uPageRect.w, c.y));\n"
        "  for (int i = 0; i < 8; i++) {\n"
        "    if (i >= uOcclN) break;\n"
        "    vec4 r = uOccl[i];\n"
        "    if (cc.x >= r.x && cc.x < r.z && cc.y >= r.y && cc.y < r.w) {\n"
        "      return vec4(0.0);\n"
        "    }\n"
        "  }\n"
        "  vec2 duv = clamp(mix(uDeskRect.xy, uDeskRect.zw, cc), vec2(0.0005), vec2(0.9995));\n"
        "  float rad = exp2(lodV);\n"
        "  if (rad < 0.75) {\n"
        "    return deskVeil(textureLod(uDesk, duv, 0.0).rgb);\n"
        "  }\n"
        "  if (rad < 2.0) {\n"
        "    vec2 o = uDeskTexel * (rad * 0.5);\n"
        "    vec3 sum = textureLod(uDesk, duv + vec2(o.x, o.y), 0.0).rgb\n"
        "             + textureLod(uDesk, duv + vec2(-o.x, o.y), 0.0).rgb\n"
        "             + textureLod(uDesk, duv + vec2(o.x, -o.y), 0.0).rgb\n"
        "             + textureLod(uDesk, duv + vec2(-o.x, -o.y), 0.0).rgb;\n"
        "    return deskVeil(sum * 0.25);\n"
        "  }\n"
        # 大半径（毛玻璃 16–24px）：中心 + 两圈 8 向圆盘抽样共 17 次，避免稀疏 9 点在
        # 大半径下把高对比内容抽成重影
        "  vec3 sum = textureLod(uDesk, duv, 0.0).rgb * 5.0;\n"
        "  for (int i = 0; i < 8; i++) {\n"
        "    float a = float(i) * 0.7853981634;\n"
        "    vec2 d = vec2(cos(a), sin(a)) * uDeskTexel * rad;\n"
        "    sum += textureLod(uDesk, duv + d * 0.32, 0.0).rgb * 1.25;\n"
        "    sum += textureLod(uDesk, duv + d * 0.78, 0.0).rgb * 0.625;\n"
        "  }\n"
        "  return deskVeil(sum / 20.0);\n"
        "}\n"
        + page_func,
        1,
    )
    # 透镜背景采样源：uDeskOn=1 且为折射材质（液态/毛玻璃）时，把页面内容（extras/覆盖层）合成到
    # 真实桌面之上；桌面不可用时退化为页面 + 色纱；纯亚克力不吃桌面（保持半透明底色）
    frag = frag.replace(
        page_fetch,
        "  vec4 pg = textureLod(uPage, puv, lodV);\n"
        "  if (uDeskOn > 0.5 && uBaseCut > 0.5) {\n"
        "    vec4 dk = sampleDesk(c, lodV);\n"
        "    return vec4(pg.rgb + dk.rgb * (1.0 - pg.a), pg.a + dk.a * (1.0 - pg.a));\n"
        "  }\n"
        "  if (uBaseCut > 0.5 && uVeilA > 0.001) {\n"
        "    return vec4(pg.rgb + uVeilCol * (uVeilA * (1.0 - pg.a)), pg.a + uVeilA * (1.0 - pg.a));\n"
        "  }\n"
        "  return pg;\n",
        1,
    )
    frag = frag.replace(
        load,
        load + "  uGlassAlpha = clamp(L.p18.y, 0.0, 1.0);\n  uBaseCut = clamp(L.p18.z, 0.0, 1.0);\n",
        1,
    )
    # 透镜内采样到的背景覆盖率（页面纹理 alpha）：折射透镜据此决定内部是不透明折射画面还是透明+高光
    frag = frag.replace(glass_decl, glass_decl + "  float pageCov = 0.0;\n", 1)
    frag = frag.replace(cov_plain, cov_plain + "      pageCov = texel.w;\n", 1)
    frag = frag.replace(cov_back, cov_back + "        pageCov = bk.a + texelG.w * (1.0 - bk.a);\n", 1)
    frag = frag.replace(cov_disp, cov_disp + "        pageCov = texelG.w;\n", 1)
    # 双源混合输出：index=1 的 alpha 是「替换下方像素的比例」——透镜内=1（玻璃体直接决定最终窗口 alpha，
    # 不被页面底色/亚克力叠加成近乎不透明），透镜外=col.a（阴影、背层按预乘 over 正常叠加）
    frag = frag.replace(
        out_decl,
        "layout(location = 0) out vec4 outColor;\nlayout(location = 0, index = 1) out vec4 outDstCut;\n",
        1,
    )
    frag = frag.replace(
        out_tail,
        "  outColor = max(col, vec4(0.0));\n  outDstCut = vec4(0.0, 0.0, 0.0, clamp(max(mask, col.a), 0.0, 1.0));\n",
        1,
    )
    frag = frag.replace(
        behind_old,
        # uBaseCut=0（纯亚克力）：alpha 固定 uGlassAlpha，gcol 已含 uSurface 底色；
        # uBaseCut=1（液态/毛玻璃）：页面自绘背景层带 alpha A=pageCov，glass 采样已是预乘（C*A + 高光/霜色），
        # 输出 alpha=max(A*uGlassAlpha, 高光亮度)：A=1 整体不透明，A=0 退化为透明+细白边/白霜，A 介于中间时桌面透出
        "  vec3 gcol = clamp(glass, vec3(0.0), vec3(1.0)) * uGlassAlpha;\n"
        "  float hlA = max(gcol.r, max(gcol.g, gcol.b));\n"
        "  float ga = uBaseCut > 0.5\n"
        "    ? clamp(max(pageCov * uGlassAlpha, hlA), 0.0, 1.0)\n"
        "    : mix(uGlassAlpha, mix(hlA, uGlassAlpha, clamp(pageCov, 0.0, 1.0)), uBaseCut);\n"
        "  vec4 behind = mix(outside, vec4(gcol, ga), mask);\n",
        1,
    )
    # 棱边高光改成各向同性细边：宽度按设备像素固定（0.9 设备像素 ≈ 1 逻辑像素，不再随控件
    # 高度缩放的 1.0 设计单位下限，竖长卡上泛光范围不再被放大到几十像素），向内侧 6 倍宽
    # 软过渡；权重去方向化、颜色统一（原左右/上下权重与蓝染在胶囊上形成梯形/三角形亮区）；
    # 顶部反射去掉水平倾斜项，左右对称。
    frag = frag.replace(rim_old, "    float rimW = max(uDevicePx * 0.9, 0.05);\n", 1)
    frag = frag.replace(rim_col_old, "    vec3 rimCol = vec3(0.94, 0.97, 1.04);\n", 1)
    frag = frag.replace(rim_tint_old, "    // rim colour kept uniform\n", 1)
    frag = frag.replace(
        rim_band_old,
        "    float rimD = dist + rimW * 1.8;\n"
        "    float rimProf = rimD < 0.0 ? smoothstep(rimW * 6.0, 0.0, -rimD) : smoothstep(rimW * 0.8, 0.0, rimD);\n"
        "    glass += rimCol * ((rimProf * uRim) + (nz2 * nz2 * nz2) * 0.01);\n",
        1,
    )
    frag = frag.replace(top_old, top_old.replace("(nx * -0.12 + 1.0)", "1.0"), 1)
    out_dir = _ROOT / "_glass_shaders"
    out_dir.mkdir(exist_ok=True)
    vert = (src_dir / "lens_inst.vert").read_text(encoding="utf-8")
    for name, text in (("lens.frag", frag), ("lens_inst.vert", vert)):
        target = out_dir / name
        if not target.is_file() or target.read_text(encoding="utf-8") != text:
            target.write_text(text, encoding="utf-8")
    RT.SHADER_DIR = out_dir


_install_translucent_shaders()

# 整窗背景 pass：替换库的 COPY_FRAG（页面全屏 quad）。页面纹理（extras 文案）叠在
# 「桌面捕获 × 色纱」之上：桌面/遮挡/色纱 uniform 与透镜着色器共用同一份 _sync_desk 推送，
# 玻璃内外同一次渲染、同一份桌面帧，窗口拖动时不再有内外错位。
# 遮挡区或桌面不可用（uDeskOn=0）时背景退化为色纱（veilA=0 即全透明，等同旧行为）。
_BG_FRAG = """#version 330 core
in vec2 vUv;
uniform sampler2D uTex;
uniform sampler2D uDesk;
uniform float uDeskOn;
uniform vec4 uDeskRect;
uniform vec4 uOccl[8];
uniform int uOcclN;
uniform vec3 uVeilCol;
uniform float uVeilA;
out vec4 outColor;
void main() {
  vec2 uv = vec2(vUv.x, 1.0 - vUv.y);
  vec4 pg = texture(uTex, uv);
  vec4 bg = vec4(uVeilCol * uVeilA, uVeilA);
  if (uDeskOn > 0.5) {
    bool occluded = false;
    for (int i = 0; i < 8; i++) {
      if (i >= uOcclN) break;
      vec4 r = uOccl[i];
      if (uv.x >= r.x && uv.x < r.z && uv.y >= r.y && uv.y < r.w) {
        occluded = true;
        break;
      }
    }
    if (!occluded) {
      vec2 duv = clamp(mix(uDeskRect.xy, uDeskRect.zw, uv), vec2(0.0005), vec2(0.9995));
      bg = vec4(mix(textureLod(uDesk, duv, 0.0).rgb, uVeilCol, uVeilA), 1.0);
    }
  }
  outColor = vec4(pg.rgb + bg.rgb * (1.0 - pg.a), pg.a + bg.a * (1.0 - pg.a));
}
"""
RT.COPY_FRAG = _BG_FRAG

_orig_build_view = GlassControl.build_view


def _build_view_track(self, ctx):
    view = _orig_build_view(self, ctx)
    role = getattr(self, "_glass_role", None)
    if role is not None:
        T._GLASS_ROLE_BY_KEY[view.key] = role
    return view


GlassControl.build_view = _build_view_track

_orig_instance_values = RT.GlassRuntime._instance_values


def _instance_values_translucent(self, page, view, cache, cw, ch):
    # 打包顺序（27 个 vec4）：p6 = uSurface（索引 24..26），p18 = (uCornerStyle, uGlassAlpha, 空闲, 空闲)
    # （索引 72..75，p18.y = 73）。
    vals = list(_orig_instance_values(self, page, view, cache, cw, ch))
    base = T._GLASS_BASE[T._GLASS_MODE]
    vals[24], vals[25], vals[26] = base.redF(), base.greenF(), base.blueF()
    vals[74] = 0.0
    dpr = float(page.dpr or 1.0)
    if T._MATERIAL in ("liquid", "frosted"):
        # 液态/毛玻璃：删掉底色（uSurface=0），内部画面来自页面自绘背景采样（预乘 alpha），
        # 透明度由背景层 alpha 与控制（uBaseCut=1）共同决定
        vals[24], vals[25], vals[26] = 0.0, 0.0, 0.0
        vals[74] = 1.0
        # 内部模糊：按逻辑像素换算成 mip LOD（2^LOD ≈ 模糊像素设备宽）；液态约 1px，
        # 毛玻璃为 16–24px（中心 16 / 边缘 24），模糊半径越大越虚
        if T._MATERIAL == "liquid":
            blur_c_px = blur_e_px = 1.0
        else:
            blur_c_px = T._FROSTED_BLUR_CENTER_PX
            blur_e_px = T._FROSTED_BLUR_EDGE_PX
        vals[20], vals[21], vals[22] = (
            math.log2(max(1.0, blur_c_px * dpr)),
            math.log2(max(1.0, blur_e_px * dpr)),
            0.0,
        )
    role = T._GLASS_ROLE_BY_KEY.get(view.key)
    if role is not None:
        if role == "button" and T.is_accent_tint_argb(view.lens.frost_center):
            alpha = T._ACCENT_BUTTON_ALPHA[T._MATERIAL][T._GLASS_MODE]
        else:
            alpha = T._GLASS_ALPHA[T._MATERIAL][T._GLASS_MODE][role]
        alpha *= T._GLASS_TRANSPARENCY
        vals[73] = max(0.0, min(1.0, alpha))  # 0 = 全透明，1 = 不透明
        vals[27] = max(0.0, min(1.0, vals[27] * T._GLASS_FROST_SCALE))   # uFrost
        vals[35] = max(0.0, min(2.0, vals[35] * T._GLASS_RIM_SCALE))     # uRim
        vals[23] = max(0.0, min(1.0, vals[23] * T._GLASS_RIM_SCALE))     # uTopRefl
        vals[48] = max(0.0, min(1.0, vals[48] * T._GLASS_SHADOW_SCALE))  # uShadowOpacity
    else:
        vals[73] = 1.0
    return tuple(vals)


RT.GlassRuntime._instance_values = _instance_values_translucent


# 折射采样用全分辨率页面纹理（库默认 0.5x 降采样，边缘折射/清晰度发虚）
RT.GlassRuntime._refract_scale = lambda self: 1.0


# ---------------- 真实桌面折射素材（DXGI interop / CPU 回退 → GL 纹理单元 7） ----------------
_GL_TEXTURE7 = 0x84C0 + 7
_GL_TEXTURE_2D = 0x0DE1
_WGL_ACCESS_READ_ONLY = 0x0000
_WGL_NAMES = ("open", "close", "register", "unregister", "lock", "unlock")


class _WglInterop:
    __slots__ = _WGL_NAMES + ("ok",)


_DESK = {
    "pending": None,       # CPU 回退待上传帧 (data, w, h)
    "tex": 0,              # CPU 回退 GL 纹理
    "size": (0, 0),
    "d3d": None,           # (device, texture, mon_x, mon_y, mon_w, mon_h, seq)
    "api": None,           # _WglInterop 或 False（扩展不可用）
    "dev": 0,              # wglDXOpenDeviceNV 句柄
    "dev_src": 0,          # 打开该句柄的 D3D device 指针
    "obj": 0,              # wglDXRegisterObjectNV 句柄
    "tex_src": 0,          # 注册的 D3D texture 指针
    "gl_tex": 0,           # interop 用 GL 纹理名
    "src": 0,              # 1 = interop 纹理有效
    "failed": False,       # interop 不可用（proto2 应回退 BitBlt）
    "drop": False,         # 下一帧 GL 线程释放 interop 对象
    "lock": None,          # DxgiCapture.draw_lock
    "geom": (0, 0, 0, 0),  # 窗口物理矩形 (x, y, w, h)
    "occl": (),            # 上层窗口遮挡矩形（画布归一化）
    "locs": None,          # (prog, {name: loc}, [uOccl[i] loc])
    "sig": None,           # 上次上传的 uniform 值签名
    "bg_locs": None,       # 整窗背景 pass（copy_program）的 uniform 位置缓存
    "bg_sig": None,        # 背景 pass 上次上传的 uniform 值签名
    "on": 0.0,             # 当前 uDeskOn
    "disabled": False,     # 自选背景图模式下禁用桌面捕获素材（uDeskOn 恒为 0）
}


def set_desk_draw_lock(lock) -> None:
    _DESK["lock"] = lock


def set_desk_d3d(device: int, tex: int, mon_x: int, mon_y: int, w: int, h: int, seq: int) -> None:
    """主线程推送 DXGI Desktop Duplication 帧：D3D11 设备 + 持久纹理指针 + 显示器物理区域。"""
    _DESK["d3d"] = (int(device), int(tex), int(mon_x), int(mon_y), int(w), int(h), int(seq))


def clear_desk_d3d() -> None:
    """停止使用 DXGI interop 纹理（GL 线程下一帧释放对象，回退 CPU/BitBlt 路径）。"""
    D = _DESK
    D["d3d"] = None
    D["failed"] = False
    D["drop"] = True


def set_desk_enabled(enabled: bool) -> None:
    """启用/停用桌面捕获素材。停用后着色器不再采样桌面（玻璃只计算软件背景）。"""
    D = _DESK
    if enabled:
        if D["disabled"]:
            D["disabled"] = False
            D["failed"] = False
            D["d3d"] = None
            D["pending"] = None
    else:
        D["disabled"] = True


def desk_d3d_failed() -> bool:
    return bool(_DESK["failed"])


def set_desk_geometry(win_x: int, win_y: int, win_w: int, win_h: int) -> None:
    _DESK["geom"] = (int(win_x), int(win_y), int(win_w), int(win_h))


def set_desk_occlusion(rects) -> None:
    _DESK["occl"] = tuple(tuple(float(v) for v in r) for r in list(rects)[:8])


def set_desk_frame(data: bytes, w: int, h: int) -> None:
    """CPU 回退：后台线程推送新桌面帧（BGRA 自上而下），GL 线程下次绘制时上传。"""
    _DESK["pending"] = (data, int(w), int(h))


def _load_wgl_interop():
    api = _WglInterop()
    api.ok = False
    for name in _WGL_NAMES:
        setattr(api, name, None)
    try:
        gl = ctypes.windll.opengl32
        gl.wglGetProcAddress.restype = ctypes.c_void_p
        gl.wglGetProcAddress.argtypes = [ctypes.c_char_p]
        H, U, B, I = ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int
        specs = {
            "open": ("wglDXOpenDeviceNV", H, H),
            "close": ("wglDXCloseDeviceNV", B, H),
            "register": ("wglDXRegisterObjectNV", H, H, H, U, U, U),
            "unregister": ("wglDXUnregisterObjectNV", B, H, H),
            "lock": ("wglDXLockObjectsNV", B, H, I, ctypes.POINTER(H)),
            "unlock": ("wglDXUnlockObjectsNV", B, H, I, ctypes.POINTER(H)),
        }
        ok = True
        for key, (fn_name, restype, *args) in specs.items():
            addr = gl.wglGetProcAddress(fn_name.encode())
            if not addr:
                ok = False
                break
            setattr(api, key, ctypes.WINFUNCTYPE(restype, *args)(addr))
        api.ok = ok
    except Exception:  # noqa: BLE001
        api.ok = False
    return api if api.ok else False


def _drop_interop(self, D) -> None:
    api = D["api"]
    if api:
        try:
            if D["obj"] and D["dev"]:
                api.unregister(D["dev"], D["obj"])
            if D["dev"]:
                api.close(D["dev"])
        except Exception:  # noqa: BLE001
            pass
    D["obj"] = D["dev"] = D["dev_src"] = D["tex_src"] = 0
    D["src"] = 0
    if D["gl_tex"]:
        gl = getattr(self, "gl", None)
        if gl is not None:
            try:
                gl.glDeleteTextures(1, (ctypes.c_uint * 1)(D["gl_tex"]))
            except Exception:  # noqa: BLE001
                pass
        D["gl_tex"] = 0


def _sync_desk(self) -> None:
    """GL 线程每帧绘制前：维护 interop 注册 / 上传回退帧 / 绑定单元 7 / 更新 uniform。"""
    gl = self.gl
    G = RT.G
    D = _DESK
    if D["drop"]:
        D["drop"] = False
        _drop_interop(self, D)
    disabled = bool(D["disabled"])
    if disabled:
        # 自选背景图等场景不需要桌面素材：立即释放 interop 并跳过上传，uDeskOn 置 0
        if D["src"] or D["obj"] or D["dev"] or D["gl_tex"]:
            _drop_interop(self, D)
        D["pending"] = None
        D["d3d"] = None
    d3d = None if disabled else D["d3d"]
    if d3d is not None and not D["failed"]:
        device, tex, _mx, _my, mw, mh, _seq = d3d
        if device and tex and mw >= 2 and mh >= 2:
            api = D["api"]
            if api is None:
                api = D["api"] = _load_wgl_interop()
            if not api:
                D["failed"] = True
            else:
                if D["src"] and (D["dev_src"] != device or D["tex_src"] != tex):
                    try:
                        if D["obj"]:
                            api.unregister(D["dev"], D["obj"])
                        if D["dev"] and D["dev_src"] != device:
                            api.close(D["dev"])
                            D["dev"] = 0
                    except Exception:  # noqa: BLE001
                        D["dev"] = 0
                    D["obj"] = 0
                    D["src"] = 0
                if not D["dev"]:
                    try:
                        dev_h = api.open(ctypes.c_void_p(device))
                    except Exception:  # noqa: BLE001
                        dev_h = 0
                    if not dev_h:
                        D["failed"] = True
                    else:
                        D["dev"] = dev_h
                        D["dev_src"] = device
                if D["dev"] and not D["obj"] and not D["failed"]:
                    if not D["gl_tex"]:
                        name = ctypes.c_uint(0)
                        gl.glGenTextures(1, ctypes.byref(name))
                        D["gl_tex"] = name.value
                        gl.glBindTexture(G.GL_TEXTURE_2D, D["gl_tex"])
                        gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_S, G.GL_CLAMP_TO_EDGE)
                        gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_T, G.GL_CLAMP_TO_EDGE)
                        gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MAG_FILTER, G.GL_LINEAR)
                        gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MIN_FILTER, G.GL_LINEAR)
                    try:
                        obj = api.register(D["dev"], ctypes.c_void_p(tex), D["gl_tex"],
                                           _GL_TEXTURE_2D, _WGL_ACCESS_READ_ONLY)
                    except Exception:  # noqa: BLE001
                        obj = 0
                    if obj:
                        D["obj"] = obj
                        D["tex_src"] = tex
                        D["src"] = 1
                    else:
                        D["failed"] = True
    pending = None if disabled else D["pending"]
    if pending is not None:
        D["pending"] = None
        data, w, h = pending
        if w >= 2 and h >= 2 and len(data) >= w * h * 4:
            if not D["tex"]:
                tex = ctypes.c_uint(0)
                gl.glGenTextures(1, ctypes.byref(tex))
                D["tex"] = tex.value
                gl.glBindTexture(G.GL_TEXTURE_2D, tex.value)
                gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_S, G.GL_CLAMP_TO_EDGE)
                gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_T, G.GL_CLAMP_TO_EDGE)
                gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MAG_FILTER, G.GL_LINEAR)
                gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MIN_FILTER, G.GL_LINEAR)
            else:
                gl.glBindTexture(G.GL_TEXTURE_2D, D["tex"])
            ptr = ctypes.cast(ctypes.c_char_p(data), ctypes.c_void_p)
            if D["size"] != (w, h):
                gl.glTexImage2D(G.GL_TEXTURE_2D, 0, G.GL_RGBA8, w, h, 0, G.GL_BGRA, G.GL_UNSIGNED_BYTE, ptr)
                D["size"] = (w, h)
            else:
                gl.glTexSubImage2D(G.GL_TEXTURE_2D, 0, 0, 0, w, h, G.GL_BGRA, G.GL_UNSIGNED_BYTE, ptr)
    d3d = None if disabled else D["d3d"]
    if d3d is not None:
        _device, _tex, mx, my, mw, mh, _seq = d3d
        if D["src"] and D["obj"]:
            on = 1.0
            bind_tex = D["gl_tex"]
            gx, gy, gw, gh = D["geom"]
            if gw > 0 and gh > 0 and mw >= 2 and mh >= 2:
                # 端点不夹到 [0,1]：窗口部分移出显示器时保持线性映射，越界部分由着色器
                # clamp 到纹理边缘（夹端点会把整个窗口的桌面画面压缩变形）
                rect = (
                    (gx - mx) / mw,
                    (gy - my) / mh,
                    (gx + gw - mx) / mw,
                    (gy + gh - my) / mh,
                )
            else:
                rect = (0.0, 0.0, 1.0, 1.0)
            texel = (1.0 / max(1, mw), 1.0 / max(1, mh))
        else:
            on = 0.0
            bind_tex = 0
            rect = (0.0, 0.0, 1.0, 1.0)
            texel = (1.0, 1.0)
    else:
        on = 0.0 if disabled else (1.0 if D["tex"] else 0.0)
        bind_tex = 0 if disabled else D["tex"]
        rect = (0.0, 0.0, 1.0, 1.0)
        w, h = D["size"]
        texel = (1.0 / max(1, w), 1.0 / max(1, h))
    gl.glActiveTexture(_GL_TEXTURE7)
    gl.glBindTexture(G.GL_TEXTURE_2D, bind_tex or getattr(self, "_dummy_tex", 0) or 0)
    gl.glActiveTexture(G.GL_TEXTURE0)
    D["on"] = on
    occl = D["occl"] if on > 0.5 else ()
    veil = T.backdrop_veil()
    sig = (on, rect, texel, occl, veil)
    # 整窗背景 pass（copy_program）：与透镜着色器共用同一份桌面/遮挡/色纱 uniform
    copy_prog = getattr(self, "copy_program", 0)
    if copy_prog:
        bg = D["bg_locs"]
        if bg is None or bg[0] != copy_prog:
            gl.glUseProgram(copy_prog)
            named = {}
            for name in ("uTex", "uDesk", "uDeskOn", "uDeskRect", "uOcclN", "uVeilCol", "uVeilA"):
                named[name] = gl.glGetUniformLocation(copy_prog, name.encode())
            arr = [gl.glGetUniformLocation(copy_prog, f"uOccl[{i}]".encode()) for i in range(8)]
            if arr[0] < 0:
                base = gl.glGetUniformLocation(copy_prog, b"uOccl")
                if base >= 0:
                    arr = [base + i for i in range(8)]
            if named["uTex"] >= 0:
                gl.glUniform1i(named["uTex"], 0)
            if named["uDesk"] >= 0:
                gl.glUniform1i(named["uDesk"], 7)
            bg = D["bg_locs"] = (copy_prog, named, arr)
            D["bg_sig"] = None
            gl.glUseProgram(0)
        if sig != D["bg_sig"]:
            D["bg_sig"] = sig
            named, arr = bg[1], bg[2]
            gl.glUseProgram(copy_prog)
            if named["uDeskOn"] >= 0:
                gl.glUniform1f(named["uDeskOn"], on)
            if named["uDeskRect"] >= 0:
                gl.glUniform4f(named["uDeskRect"], *rect)
            if named["uOcclN"] >= 0:
                gl.glUniform1i(named["uOcclN"], len(occl))
            for i, r in enumerate(occl):
                if i < 8 and arr[i] >= 0:
                    gl.glUniform4f(arr[i], *r)
            if named["uVeilCol"] >= 0:
                gl.glUniform3f(named["uVeilCol"], veil[0], veil[1], veil[2])
            if named["uVeilA"] >= 0:
                gl.glUniform1f(named["uVeilA"], veil[3])
            gl.glUseProgram(0)
    prog = self._instanced_program()
    if not prog:
        return
    locs = D["locs"]
    if locs is None or locs[0] != prog:
        gl.glUseProgram(prog)
        named = {}
        for name in (
            "uDesk", "uDeskOn", "uDeskRect", "uDeskTexel", "uOcclN", "uVeilCol", "uVeilA",
        ):
            named[name] = gl.glGetUniformLocation(prog, name.encode())
        arr = [gl.glGetUniformLocation(prog, f"uOccl[{i}]".encode()) for i in range(8)]
        if arr[0] < 0:
            base = gl.glGetUniformLocation(prog, b"uOccl")
            if base >= 0:
                arr = [base + i for i in range(8)]
        if named["uDesk"] >= 0:
            gl.glUniform1i(named["uDesk"], 7)
        locs = D["locs"] = (prog, named, arr)
        D["sig"] = None
        gl.glUseProgram(0)
    if sig != D["sig"]:
        D["sig"] = sig
        named, arr = locs[1], locs[2]
        gl.glUseProgram(prog)
        if named["uDeskOn"] >= 0:
            gl.glUniform1f(named["uDeskOn"], on)
        if named["uDeskRect"] >= 0:
            gl.glUniform4f(named["uDeskRect"], *rect)
        if named["uDeskTexel"] >= 0:
            gl.glUniform2f(named["uDeskTexel"], *texel)
        if named["uOcclN"] >= 0:
            gl.glUniform1i(named["uOcclN"], len(occl))
        for i, r in enumerate(occl):
            if i < 8 and arr[i] >= 0:
                gl.glUniform4f(arr[i], *r)
        if named["uVeilCol"] >= 0:
            gl.glUniform3f(named["uVeilCol"], veil[0], veil[1], veil[2])
        if named["uVeilA"] >= 0:
            gl.glUniform1f(named["uVeilA"], veil[3])
        gl.glUseProgram(0)


def _interop_lock(D) -> bool:
    api = D["api"]
    if not (api and D["dev"] and D["obj"]):
        return False
    try:
        arr = (ctypes.c_void_p * 1)(D["obj"])
        return bool(api.lock(D["dev"], 1, arr))
    except Exception:  # noqa: BLE001
        return False


def _interop_unlock(D) -> None:
    api = D["api"]
    if api and D["dev"] and D["obj"]:
        try:
            arr = (ctypes.c_void_p * 1)(D["obj"])
            api.unlock(D["dev"], 1, arr)
        except Exception:  # noqa: BLE001
            pass


def _set_desk_on(self, value: float) -> None:
    gl = self.gl
    for key in ("locs", "bg_locs"):
        locs = _DESK.get(key)
        if not locs:
            continue
        loc = locs[1].get("uDeskOn", -1)
        if loc >= 0:
            gl.glUseProgram(locs[0])
            gl.glUniform1f(loc, value)
    gl.glUseProgram(0)


# ---------------- 页面切换过渡（旧帧/新帧 GPU 快照交叉淡化） ----------------
# 切换瞬间把窗口当前显示帧（premultiplied RGBA）从 FBO 直接 blit 进 old_tex（GPU 拷贝，不读回
# CPU）；下一帧正常渲染新页到窗口 FBO，再 blit 进 new_tex，并在同一帧内把 old_tex/new_tex
# 混合输出——中间帧不会上屏。此后每帧只画一张全屏 quad（mix(新帧, 旧帧, alpha)），跳过页面
# 纹理上传与透镜重建，没有位移/整屏遮罩，不会闪、不会抖、不掉帧。
_NAV_FRAG = """#version 330 core
in vec2 vUv;
uniform sampler2D uOld;
uniform sampler2D uNew;
uniform float uAlpha;
uniform float uDim;
out vec4 outColor;
void main() {
  vec2 uv = vec2(vUv.x, 1.0 - vUv.y);
  outColor = mix(texture(uNew, uv), texture(uOld, uv), uAlpha) * (1.0 - uDim);
}
"""
# 点击后的即时反馈压暗幅度：旧帧先轻压暗一档上屏（让点击立刻有视觉响应），
# 随旧帧淡出（dim = _NAV_FEEDBACK_DIM * alpha）平滑归零
_NAV_FEEDBACK_DIM = 0.04

_NAV = {
    "mode": "idle",     # "idle" | "feedb"（反馈帧） | "prepare"（渲染新页） | "blend"
    "old_tex": 0,
    "new_tex": 0,
    "old_fbo": 0,
    "new_fbo": 0,
    "tex_w": 0,
    "tex_h": 0,
    "alpha": 1.0,       # 旧帧权重（1 → 0 淡出）
    "prog": 0,
    "locs": None,       # (uOld, uNew, uAlpha, uDim)
    "rt": 0,            # 所属运行时对象 id（上下文重建后 GL 名称作废）
    "drop": False,
    "refresh": False,   # 过渡结束后的下一帧需整帧重绘，恢复真实页面渲染
}


def nav_mode() -> str:
    return _NAV["mode"]


def set_nav_progress(alpha: float) -> None:
    _NAV["alpha"] = max(0.0, min(1.0, float(alpha)))


def clear_nav_frames() -> None:
    _NAV.update({"mode": "idle", "drop": True, "refresh": True})


def _alloc_tex_fbo(gl, w: int, h: int):
    G = RT.G
    tex = ctypes.c_uint(0)
    gl.glGenTextures(1, ctypes.byref(tex))
    if not tex.value:
        return None
    gl.glBindTexture(G.GL_TEXTURE_2D, tex.value)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_S, G.GL_CLAMP_TO_EDGE)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_T, G.GL_CLAMP_TO_EDGE)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MAG_FILTER, G.GL_LINEAR)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MIN_FILTER, G.GL_LINEAR)
    gl.glTexImage2D(G.GL_TEXTURE_2D, 0, G.GL_RGBA8, w, h, 0, G.GL_RGBA, G.GL_UNSIGNED_BYTE, None)
    fbo = ctypes.c_uint(0)
    gl.glGenFramebuffers(1, ctypes.byref(fbo))
    if not fbo.value:
        gl.glDeleteTextures(1, (ctypes.c_uint * 1)(tex.value))
        return None
    prev_d = ctypes.c_int(0)
    gl.glGetIntegerv(G.GL_DRAW_BINDING, ctypes.byref(prev_d))
    gl.glBindFramebuffer(G.GL_FRAMEBUFFER, fbo.value)
    gl.glFramebufferTexture2D(G.GL_FRAMEBUFFER, G.GL_COLOR_ATTACHMENT0, G.GL_TEXTURE_2D, tex.value, 0)
    complete = gl.glCheckFramebufferStatus(G.GL_FRAMEBUFFER) == G.GL_FRAMEBUFFER_COMPLETE
    gl.glBindFramebuffer(G.GL_FRAMEBUFFER, prev_d.value)
    if not complete:
        gl.glDeleteFramebuffers(1, (ctypes.c_uint * 1)(fbo.value))
        gl.glDeleteTextures(1, (ctypes.c_uint * 1)(tex.value))
        return None
    return tex.value, fbo.value


def _delete_tex_fbo(gl, tex: int, fbo: int) -> None:
    if tex:
        try:
            gl.glDeleteTextures(1, (ctypes.c_uint * 1)(tex))
        except Exception:  # noqa: BLE001
            pass
    if fbo:
        try:
            gl.glDeleteFramebuffers(1, (ctypes.c_uint * 1)(fbo))
        except Exception:  # noqa: BLE001
            pass


def _delete_nav_objects(gl, N: dict) -> None:
    """删除旧/新帧纹理与 FBO；调用方保证 GL 上下文已 current。"""
    for key in ("old_tex", "new_tex"):
        tex = N[key]
        N[key] = 0
        if tex:
            try:
                gl.glDeleteTextures(1, (ctypes.c_uint * 1)(tex))
            except Exception:  # noqa: BLE001
                pass
    for key in ("old_fbo", "new_fbo"):
        fbo = N[key]
        N[key] = 0
        if fbo:
            try:
                gl.glDeleteFramebuffers(1, (ctypes.c_uint * 1)(fbo))
            except Exception:  # noqa: BLE001
                pass
    N["tex_w"] = 0
    N["tex_h"] = 0


def _drop_nav_textures(rt) -> None:
    # 过渡结束：old/new 纹理保留复用（下次点击不再重新分配显存）
    N = _NAV
    N["drop"] = False
    try:
        if N["rt"] != id(rt):
            N.update({"old_tex": 0, "new_tex": 0, "old_fbo": 0, "new_fbo": 0, "tex_w": 0, "tex_h": 0})
    except Exception:  # noqa: BLE001
        pass


def _ensure_nav_old(rt, N: dict, w: int, h: int) -> bool:
    """准备 old 帧纹理与 FBO（尺寸匹配且未作废时复用）。"""
    if N["rt"] != id(rt):
        # 上下文已重建：旧 GL 名称作废，不能也不需要在旧上下文里删除
        N.update({"old_tex": 0, "new_tex": 0, "old_fbo": 0, "new_fbo": 0, "tex_w": 0, "tex_h": 0,
                  "prog": 0, "locs": None, "rt": id(rt)})
    if not (N["tex_w"] == w and N["tex_h"] == h):
        gl = rt.gl
        _delete_nav_objects(gl, N)
        t = _alloc_tex_fbo(gl, w, h)
        if t is None:
            return False
        N["old_tex"], N["old_fbo"] = t
        N["tex_w"], N["tex_h"] = w, h
    if not N["old_tex"] or not N["old_fbo"]:
        t = _alloc_tex_fbo(rt.gl, w, h)
        if t is None:
            return False
        N["old_tex"], N["old_fbo"] = t
        N["tex_w"], N["tex_h"] = w, h
    return True


def _ensure_nav_targets(rt, N: dict, w: int, h: int) -> bool:
    """准备 old/new 两张自有 RGBA8 离屏纹理及其 FBO（尺寸/运行时变化时重建）。"""
    if N["rt"] != id(rt):
        N.update({"old_tex": 0, "new_tex": 0, "old_fbo": 0, "new_fbo": 0, "tex_w": 0, "tex_h": 0,
                  "prog": 0, "locs": None, "rt": id(rt)})
    if N["tex_w"] == w and N["tex_h"] == h and N["old_tex"] and N["new_tex"]:
        return True
    if not _ensure_nav_old(rt, N, w, h):
        return False
    if not N["new_tex"]:
        t = _alloc_tex_fbo(rt.gl, w, h)
        if t is None:
            return False
        N["new_tex"], N["new_fbo"] = t
    return True


def _blit_fbo(gl, src_fbo: int, dst_fbo: int, w: int, h: int) -> bool:
    """把 src 的整幅画面上下翻转后拷进 dst 的附着纹理（行序与 QImage 一致，供 1-v 采样）。"""
    G = RT.G
    prev_d = ctypes.c_int(0)
    prev_r = ctypes.c_int(0)
    gl.glGetIntegerv(G.GL_DRAW_BINDING, ctypes.byref(prev_d))
    gl.glGetIntegerv(G.GL_READ_BINDING, ctypes.byref(prev_r))
    while gl.glGetError() != 0:
        pass
    gl.glBindFramebuffer(G.GL_READ_FRAMEBUFFER, src_fbo)
    gl.glReadBuffer(G.GL_COLOR_ATTACHMENT0)
    gl.glBindFramebuffer(G.GL_DRAW_FRAMEBUFFER, dst_fbo)
    gl.glBlitFramebuffer(0, 0, w, h, 0, h, w, 0, G.GL_COLOR_BUFFER_BIT, G.GL_NEAREST)
    ok = gl.glGetError() == 0
    gl.glBindFramebuffer(G.GL_DRAW_FRAMEBUFFER, prev_d.value)
    gl.glBindFramebuffer(G.GL_READ_FRAMEBUFFER, prev_r.value)
    return ok


def capture_nav_old(scene) -> bool:
    """主线程：把窗口当前显示帧 GPU 拷贝到旧帧纹理，进入 prepare（下一帧正常渲染新页并混合）。"""
    N = _NAV
    rt = getattr(scene, "_runtime", None)
    try:
        if rt is None or not scene.isValid():
            return False
        ok = scene.makeCurrent()
        if ok is False:
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        fbo = int(scene.defaultFramebufferObject() or 0)
        if fbo <= 0:
            return False
        page = scene._page_now()
        w = max(1, int(round(page.width * page.dpr)))
        h = max(1, int(round(page.height * page.dpr)))
        if not _ensure_nav_targets(rt, N, w, h):
            return False
        if not _blit_fbo(rt.gl, fbo, N["old_fbo"], w, h):
            return False
        N["alpha"] = 1.0
        N["mode"] = "feedb"
        N["drop"] = False
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        try:
            scene.doneCurrent()
        except Exception:  # noqa: BLE001
            pass


def _nav_blend_pass(rt, page) -> bool:
    """GL 线程：绘制双帧混合画面；返回 True 表示本帧已画完。"""
    N = _NAV
    w = max(1, int(round(page.width * page.dpr)))
    h = max(1, int(round(page.height * page.dpr)))
    if N["rt"] != id(rt) or N["tex_w"] != w or N["tex_h"] != h:
        return False
    if not N["old_tex"] or not N["new_tex"]:
        return False
    try:
        gl = rt.gl
        G = RT.G
        if not N["prog"]:
            prog = G.compile_program(gl, RT.QUAD_VERT, _NAV_FRAG, [(0, "aPos"), (1, "aUv")])
            N["prog"] = prog
            N["locs"] = (
                gl.glGetUniformLocation(prog, b"uOld"),
                gl.glGetUniformLocation(prog, b"uNew"),
                gl.glGetUniformLocation(prog, b"uAlpha"),
                gl.glGetUniformLocation(prog, b"uDim"),
            )
        loc_old, loc_new, loc_alpha, loc_dim = N["locs"]
        gl.glDisable(G.GL_SCISSOR_TEST)
        gl.glDisable(G.GL_BLEND)
        gl.glViewport(0, 0, w, h)
        gl.glActiveTexture(G.GL_TEXTURE0)
        gl.glBindTexture(G.GL_TEXTURE_2D, N["old_tex"])
        gl.glActiveTexture(G.GL_TEXTURE0 + 1)
        gl.glBindTexture(G.GL_TEXTURE_2D, N["new_tex"])
        gl.glUseProgram(N["prog"])
        gl.glUniform1i(loc_old, 0)
        gl.glUniform1i(loc_new, 1)
        gl.glUniform1f(loc_alpha, N["alpha"])
        gl.glUniform1f(loc_dim, _NAV_FEEDBACK_DIM * N["alpha"])
        gl.glBindVertexArray(rt.vao.value)
        gl.glDrawArrays(G.GL_TRIANGLES, 0, 6)
        gl.glBindVertexArray(0)
        gl.glUseProgram(0)
        gl.glActiveTexture(G.GL_TEXTURE0)
        return True
    except Exception:  # noqa: BLE001 - 混合失败则退回正常渲染
        return False


def _nav_prepare_finish(rt, page) -> None:
    """prepare 帧收尾：新页已正常渲染到窗口 FBO，把它拷进 new_tex 后同帧改画混合帧。"""
    N = _NAV
    try:
        w = max(1, int(round(page.width * page.dpr)))
        h = max(1, int(round(page.height * page.dpr)))
        # 尺寸或运行时不匹配时旧帧纹理已失效，直接放弃过渡（新页已经画好）
        if N["rt"] != id(rt) or N["tex_w"] != w or N["tex_h"] != h or not N["old_tex"]:
            N["mode"] = "idle"
            return
        gl = rt.gl
        G = RT.G
        src = ctypes.c_int(0)
        gl.glGetIntegerv(G.GL_READ_BINDING, ctypes.byref(src))
        if src.value <= 0 or not _blit_fbo(gl, src.value, N["new_fbo"], w, h):
            N["mode"] = "idle"
            return
        N["mode"] = "blend"
        if not _nav_blend_pass(rt, page):
            N["mode"] = "idle"
    except Exception:  # noqa: BLE001
        N["mode"] = "idle"


_orig_render = RT.GlassRuntime.render


def _render_with_desk(self, page, band=None, *, draw_page_quad=True):
    N = _NAV
    if N["drop"]:
        _drop_nav_textures(self)
    if N["mode"] == "feedb":
        # 即时反馈帧：只画压暗的旧帧（0.1ms），让点击立刻上屏一帧响应；下一帧渲染新页（prepare）
        if _nav_blend_pass(self, page):
            N["mode"] = "prepare"
            return
        N["mode"] = "idle"
    if N["mode"] == "blend":
        # 过渡帧：只画旧/新帧混合 quad，不跑页面纹理上传与透镜重建
        if _nav_blend_pass(self, page):
            return
        N["mode"] = "idle"
        N["refresh"] = True
    if N["refresh"]:
        N["refresh"] = False
        self.invalidate()
    # 整帧持有 DxgiCapture.draw_lock（与 worker CopyResource 互斥）+ wglDXLockObjectsNV，
    # 保证 GL 采样到的是完整的一帧桌面纹理；锁拿不到时本帧不带桌面素材
    D = _DESK
    lock = D["lock"]
    held = lock is None or lock.acquire(timeout=0.05)
    locked = False
    disabled_on = False
    try:
        if held:
            _sync_desk(self)
        elif D["on"] > 0.5:
            _set_desk_on(self, 0.0)
            disabled_on = True
        if held and D["src"] and D["obj"]:
            if _interop_lock(D):
                locked = True
            elif D["on"] > 0.5:
                _set_desk_on(self, 0.0)
                disabled_on = True
        # 桌面纹理每帧在变（窗口拖动/遮挡/桌面内容），而运行时局部刷新只跟踪控件与页面版本，
        # 透镜指纹不含桌面素材：不失效缓存的话 render() 会判定无变化直接跳过，玻璃停在旧画面
        if D["on"] > 0.5 and not disabled_on:
            self.invalidate()
        try:
            _orig_render(self, page, band, draw_page_quad=draw_page_quad)
        finally:
            if locked:
                _interop_unlock(D)
            elif disabled_on and D["on"] > 0.5:
                _set_desk_on(self, 1.0)
    finally:
        if held and lock is not None:
            lock.release()
    if N["mode"] == "prepare":
        _nav_prepare_finish(self, page)


RT.GlassRuntime.render = _render_with_desk

_orig_dispose = RT.GlassRuntime.dispose


def _dispose_nav(self) -> None:
    N = _NAV
    if N["rt"] == id(self):
        try:
            _delete_nav_objects(self.gl, N)
            if N["prog"]:
                self.gl.glDeleteProgram(N["prog"])
        except Exception:  # noqa: BLE001
            pass
    N.update({"mode": "idle", "old_tex": 0, "new_tex": 0, "old_fbo": 0, "new_fbo": 0,
              "tex_w": 0, "tex_h": 0, "alpha": 1.0, "prog": 0, "locs": None, "rt": 0,
              "drop": False, "refresh": False})
    return _orig_dispose(self)


RT.GlassRuntime.dispose = _dispose_nav


_orig_flush_batch = RT.GlassRuntime._flush_batch


def _flush_batch_dual_source(self, page, items, page_tex_override=None):
    # 双源混合 ONE, ONE_MINUS_SRC1_ALPHA：透镜内像素整体替换（透明玻璃下不会透出页面底色并叠加 alpha）
    self.gl.glBlendFunc(0x0001, 0x88FC)
    return _orig_flush_batch(self, page, items, page_tex_override)


RT.GlassRuntime._flush_batch = _flush_batch_dual_source


# 分数 DPR（Win11 常见 1.25/1.5/1.75）下，库的 layer_bounds() 把 front/back 紧致层边界
# 取整到逻辑像素：逻辑整数 × 1.5 落在半物理像素上（如 17 × 1.5 = 25.5），GL_LINEAR 采样
# 正好取在两个纹素中间 → 按钮文字横向 50/50 混合、细笔画发虚"显示不全"。
# 在生成层纹理前把边界对齐到物理像素网格，让纹素与屏幕像素 1:1 对齐。
def _snap_layer_rect(rect, dpr):
    if rect is None:
        return None
    x, y, w, h = rect
    x0, y0 = round(x * dpr), round(y * dpr)
    x1, y1 = round((x + w) * dpr), round((y + h) * dpr)
    if x1 <= x0:
        x1 = x0 + 1
    if y1 <= y0:
        y1 = y0 + 1
    return (x0 / dpr, y0 / dpr, (x1 - x0) / dpr, (y1 - y0) / dpr)


_orig_prepare_lens = RT.GlassRuntime._prepare_lens


def _prepare_lens_pixel_snapped(self, page, view, capture=None):
    dpr = page.dpr
    view.front_rect = _snap_layer_rect(view.front_rect, dpr)
    view.back_rect = _snap_layer_rect(view.back_rect, dpr)
    return _orig_prepare_lens(self, page, view, capture)


RT.GlassRuntime._prepare_lens = _prepare_lens_pixel_snapped


def _upload_refr_texture(self, bg: QImage, dev_w: int, dev_h: int) -> None:
    """页面图像（RGBA，透明底）按 refract 缩放上传为 uPage 纹理；lens 采样到透明 → 只剩卡片底色。"""
    G = RT.G
    refr_conv = QImage.Format.Format_RGBA8888_Premultiplied
    refr_fmt = (G.GL_RGBA8, G.GL_RGBA, G.GL_UNSIGNED_BYTE, 4)
    # 毛玻璃模糊半径 16–24px（DPR 1.5 时 LOD 4.6–5.2），mip 链不能只到第 4 级
    max_level = None
    scale = self._refract_scale()
    tw = max(1, round(dev_w * scale))
    th = max(1, round(dev_h * scale))
    if bg.width() != tw or bg.height() != th:
        refr = bg.scaled(
            tw, th, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
        ).convertToFormat(refr_conv)
    else:
        refr = bg.convertToFormat(refr_conv)
    self.page_tex = self._upload(self.page_tex, refr, True, *refr_fmt, max_level)


def _upload_page_textures_glass(self, img: QImage, *, need_sharp: bool = True) -> None:
    # 页面画布自身不绘制内容（paint 为空，整张只填 surface 色），sharp 与 refr 内容完全一致：
    # 只上传一张带 mipmap 的 RGBA8 纹理，_page_sharp_tex 复用 page_tex（省一次全屏上传）；
    # 跨页切换时新页面图仍是同一张 surface 填充，像素字节未变则连这一次上传也跳过。
    key = (img.width(), img.height(), img.format())
    snap = getattr(self, "_page_snap", None)
    data = None
    if self.page_tex and snap is not None and snap[0] == key and snap[1] == self.page_tex:
        data = img.constBits().tobytes()
        if data == snap[2]:
            if need_sharp:
                self._page_sharp_tex = self.page_tex
            return
    _upload_refr_texture(self, img, img.width(), img.height())
    if data is None:
        data = img.constBits().tobytes()
    self._page_snap = (key, self.page_tex, data)
    if need_sharp:
        self._page_sharp_tex = self.page_tex


RT.GlassRuntime._upload_page_textures = _upload_page_textures_glass


def _capture_region_full(self, page, cap) -> int:
    """重写库的 _capture_region：截屏缩放铺满整张 backdrop 纹理。

    库把局部截屏写进复用大纹理的左上角 (0,0,bw,bh)，而 _uv_rect_for 按整张纹理
    归一化 UV；纹理比本次截屏大时采样会错位到旧内容/黑区（透明页面下透镜内出现黑条）。
    """
    G = RT.G
    gl = self.gl
    x0, y0, x1, y1 = cap
    if x1 <= x0 or y1 <= y0:
        return 0
    bw = max(2, round((x1 - x0) * self.backdrop_scale))
    bh = max(2, round((y1 - y0) * self.backdrop_scale))
    gl.glActiveTexture(G.GL_TEXTURE0 + 2)
    if not self._ensure_backdrop(bw, bh):
        return 0
    self._backdrop_last_frame = self._frame
    tw, th = self._backdrop_size
    read0 = ctypes.c_int(0)
    draw0 = ctypes.c_int(0)
    gl.glGetIntegerv(G.GL_READ_BINDING, ctypes.byref(read0))
    gl.glGetIntegerv(G.GL_DRAW_BINDING, ctypes.byref(draw0))
    src = draw0.value or read0.value
    if self._scissor_box is not None:
        gl.glDisable(G.GL_SCISSOR_TEST)
    gl.glBindFramebuffer(G.GL_READ_FRAMEBUFFER, src)
    gl.glBindFramebuffer(G.GL_DRAW_FRAMEBUFFER, self._backdrop_fbo)
    gl.glBlitFramebuffer(x0, y0, x1, y1, 0, 0, tw, th, G.GL_COLOR_BUFFER_BIT, G.GL_LINEAR)
    gl.glBindFramebuffer(G.GL_DRAW_FRAMEBUFFER, draw0.value)
    gl.glBindFramebuffer(G.GL_READ_FRAMEBUFFER, read0.value)
    gl.glActiveTexture(G.GL_TEXTURE0 + 2)
    gl.glBindTexture(G.GL_TEXTURE_2D, self._backdrop_tex)
    gl.glGenerateMipmap(G.GL_TEXTURE_2D)
    if self._scissor_box is not None:
        bx0, by0, bx1, by1 = self._scissor_box
        gl.glEnable(G.GL_SCISSOR_TEST)
        gl.glScissor(bx0, by0, bx1 - bx0, by1 - by0)
    return self._backdrop_tex


RT.GlassRuntime._capture_region = _capture_region_full


def _ensure_backdrop_rgba(self, w: int, h: int) -> bool:
    """强制 backdrop 纹理为 RGBA8（库默认优先 RGB565 无 alpha）。

    半透明页面下捕获到的帧缓冲是预乘像素（卡片 alpha≈0.5 → rgb 只有一半亮度），
    纹理若不带 alpha 通道会被 blit 丢成 alpha=1，shader 里 (1 - texel.w)*uSurface
    的补底失效 → 叠在卡片上的低 tint 按钮/徽标整块发灰。保留 alpha 才能正确合成。
    """
    G = RT.G
    if self._backdrop_tex and self._frame - self._backdrop_last_frame > 120:
        self.release_backdrop()
    if self._backdrop_tex and self._backdrop_size[0] >= w and self._backdrop_size[1] >= h:
        return True
    gl = self.gl
    self.release_backdrop()
    tex = ctypes.c_uint(0)
    gl.glGenTextures(1, ctypes.byref(tex))
    gl.glBindTexture(G.GL_TEXTURE_2D, tex.value)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_S, G.GL_CLAMP_TO_EDGE)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_WRAP_T, G.GL_CLAMP_TO_EDGE)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MAG_FILTER, G.GL_LINEAR)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MIN_FILTER, G.GL_LINEAR_MIPMAP_LINEAR)
    gl.glTexParameteri(G.GL_TEXTURE_2D, G.GL_TEXTURE_MAX_LEVEL, 4)
    self._tex_image(G.GL_TEXTURE_2D, 0, G.GL_RGBA8, w, h, 0, G.GL_RGBA, G.GL_UNSIGNED_BYTE, ctypes.c_void_p(0))
    fbo = ctypes.c_uint(0)
    gl.glGenFramebuffers(1, ctypes.byref(fbo))
    draw0 = ctypes.c_int(0)
    gl.glGetIntegerv(G.GL_DRAW_BINDING, ctypes.byref(draw0))
    gl.glBindFramebuffer(G.GL_DRAW_FRAMEBUFFER, fbo.value)
    gl.glFramebufferTexture2D(G.GL_DRAW_FRAMEBUFFER, G.GL_COLOR_ATTACHMENT0, G.GL_TEXTURE_2D, tex.value, 0)
    ok = gl.glCheckFramebufferStatus(G.GL_DRAW_FRAMEBUFFER) == G.GL_FRAMEBUFFER_COMPLETE
    gl.glBindFramebuffer(G.GL_DRAW_FRAMEBUFFER, draw0.value)
    if not ok:
        gl.glDeleteTextures(1, (ctypes.c_uint * 1)(tex.value))
        gl.glDeleteFramebuffers(1, (ctypes.c_uint * 1)(fbo.value))
        return False
    levels = RT._mip_levels(w, h, 4)
    self._tex_size[tex.value] = (w, h, 4, levels - 1)
    self._tex_fmt[tex.value] = G.GL_RGBA8
    self._tex_mip.add(tex.value)
    self._backdrop_tex = tex.value
    self._backdrop_fbo = fbo.value
    self._backdrop_size = (w, h)
    return True


RT.GlassRuntime._ensure_backdrop = _ensure_backdrop_rgba


# ---------------- 悬停光效补丁 ----------------
# 库 0.7.0 从未把 GlassControl.pointer_active 置 True，悬停高光只在鼠标每次移动时闪现、
# 静止 0.2s 后衰减消失；这里按指针是否悬停在控件上同步它，使微反馈在静止时保留。
_orig_pointer_move = GlassControl.pointer_move
_orig_pointer_leave = GlassControl.pointer_leave
_orig_pointer_press = GlassControl.pointer_press


def _pointer_move_sync(self, point, pressed):
    _orig_pointer_move(self, point, pressed)
    self.pointer_active = self.hovered


def _pointer_leave_sync(self):
    _orig_pointer_leave(self)
    self.pointer_active = False


def _pointer_press_sync(self, point, button_id=0):
    ok = _orig_pointer_press(self, point, button_id)
    if ok:
        self.pointer_active = True
    return ok


GlassControl.pointer_move = _pointer_move_sync
GlassControl.pointer_leave = _pointer_leave_sync
GlassControl.pointer_press = _pointer_press_sync


# ---------------- 覆盖层（标题栏）指针转发 ----------------
# 标题栏是盖在 GlassScene 之上的透明子控件：光标移上去时场景收到 leaveEvent，库会清空所有
# 控件的悬停/指针激活状态，悬停追光 0.2~0.8s 衰减消失（拖动窗口时尤其明显）。场景收到 leave
# 时若光标几何上仍在场景内，改为按映射坐标继续驱动指针；标题栏等覆盖层上的移动由
# proto2.eventFilter 转发给 feed_pointer_from_overlay，离开整个窗口才真正清理。
_orig_scene_leave = GlassScene.leaveEvent


def _scene_leave_keep_inside(self, e) -> None:
    if self.isVisible():
        local = self.mapFromGlobal(QCursor.pos())
        if self.rect().contains(local):
            feed_pointer_from_overlay(self, QPointF(local))
            return
    _orig_scene_leave(self, e)


def feed_pointer_from_overlay(scene, point: QPointF) -> None:
    """把覆盖在场景之上的子控件（标题栏）上的指针位置折算成场景坐标继续驱动悬停。"""
    if scene is None:
        return
    scene._pointer = QPointF(point)
    scene._pointer_active = True
    pressed = bool(QGuiApplication.mouseButtons() & Qt.MouseButton.LeftButton)
    modal = scene._modal()
    pool = [modal] if modal is not None else scene.controls
    before = {c for c in pool if c.hovered or c.pressed}
    for c in pool:
        c.pointer_move(scene._pointer, pressed)
    for c in pool:
        if c in before or c.hovered or c.pressed:
            scene.wake(c)
    if modal is not None:
        scene.update()


def clear_scene_pointer(scene) -> None:
    """光标离开整个窗口：清空场景的悬停/指针激活状态（与库 leaveEvent 语义一致）。"""
    if scene is None:
        return
    scene._pointer_active = False
    for c in scene.controls:
        c.pointer_leave()
    scene.wake()


GlassScene.leaveEvent = _scene_leave_keep_inside
