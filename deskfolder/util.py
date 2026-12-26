# -*- coding: utf-8 -*-
"""壁纸读取、图标提取、配置存储。"""
import os
import re
import io
import json
import sys
import struct
import hashlib
import winreg

# 注意：PIL 和 pefile 都是纯 Python 的大包，开机冷启动时导入很贵（要读一堆小文件）。
# 这里刻意**不在模块顶层导入**，改到真正用到的函数里再导入 —— 卡片才能先画出来。
_UNLOADED = object()          # 哨兵：区分"还没试过导入"和"导入失败"
_PEFILE = _UNLOADED
# ---------------------------------------------------------------- 路径
APP_DIR = os.path.join(
    os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'DeskFolder')
DATA_DIR = os.path.join(APP_DIR, 'Folders')
CACHE_DIR = os.path.join(APP_DIR, 'icons')
CONFIG_FILE = os.path.join(APP_DIR, 'config.json')
SHELL32 = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'),
                       'System32', 'shell32.dll')

for _d in (APP_DIR, DATA_DIR, CACHE_DIR):
    os.makedirs(_d, exist_ok=True)


# ---------------------------------------------------------------- 配置
DEFAULT_CONFIG = {
    'cols': 3,          # 新建文件夹的默认列数（没有单独的设置入口，固定 3×3）
    'rows': 3,          # 新建文件夹的默认行数
    'card_alpha': 70,   # 卡片不透明度 0-255，越小越透
    'show_title': True,  # 是否显示文件夹名称（标题栏）
    'show_names': False,  # 是否显示图标下面的软件名
    'marks': {},        # 图标标记：{文件名: 一个字}
    'folders': [],
    # 备忘录卡片（原 desktop-memo 组件）：位置 / 视图 / 待办条目
    'memo': {'visible': True, 'view': 'todo', 'x': None, 'y': None,
             'locked': False, 'items': []},
}


from deskstore import read_json, write_json


def load_config():
    cfg = read_json(CONFIG_FILE, required=('folders',))
    for key, value in DEFAULT_CONFIG.items():
        cfg.setdefault(key, json.loads(json.dumps(value)))
    # 旧版标记仅迁移到当前确实含有对应文件的卡片。
    legacy = cfg.pop('marks', {})
    for folder in cfg['folders']:
        directory = folder_path(folder['name'])
        marks = folder.setdefault('marks', {})
        for name, mark in legacy.items():
            if os.path.isfile(os.path.join(directory, name)) or os.path.isdir(os.path.join(directory, name)):
                marks.setdefault(name, mark)
    return cfg


def save_config(cfg):
    write_json(CONFIG_FILE, cfg, required=('folders',))


def check_name(name, cfg, current=None):
    if (not name or name != name.rstrip(' .') or _safe_name(name) != name
            or any(ord(c) < 32 for c in name)
            or re.fullmatch(r'(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])', name.split('.')[0], re.I)):
        raise ValueError('请使用有效的 Windows 文件夹名称。')
    key = os.path.normcase(folder_path(name))
    for f in cfg['folders']:
        if f is not current and os.path.normcase(folder_path(f['name'])) == key:
            raise ValueError('已有同名卡片，请换一个名称。')
    if os.path.lexists(key) and (not current or key != os.path.normcase(folder_path(current['name']))):
        raise ValueError('数据目录中已存在同名项目，请换一个名称。')


def _safe_name(name):
    return re.sub(r'[\\/:*?"<>|]', '_', name) or 'folder'


def folder_path(name):
    """文件夹的数据目录路径（只算路径，不创建）。"""
    leaf = _safe_name(name)
    if not leaf.rstrip(' .'):
        raise ValueError('无效的数据目录名称，请检查配置文件。')
    return os.path.join(DATA_DIR, leaf)


def folder_dir(name):
    """文件夹的数据目录，不存在就创建。"""
    d = folder_path(name)
    os.makedirs(d, exist_ok=True)
    return d


# ---------------------------------------------------------------- 壁纸
def wallpaper_path():
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\Desktop')
        p, _ = winreg.QueryValueEx(k, 'WallPaper')
        winreg.CloseKey(k)
        return p
    except Exception:
        return ''


def background_color():
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\Colors')
        v, _ = winreg.QueryValueEx(k, 'Background')
        winreg.CloseKey(k)
        r, g, b = (int(x) for x in v.split()[:3])
        return (r, g, b)
    except Exception:
        return (32, 42, 52)


_WP = {'key': None, 'img': None}


def wallpaper_image(w, h):
    """按 cover 方式得到屏幕尺寸的壁纸（带缓存）。"""
    from PIL import Image
    p = wallpaper_path()
    mtime = 0
    try:
        mtime = os.path.getmtime(p) if p and os.path.isfile(p) else 0
    except Exception:
        pass
    key = (p, mtime, w, h)
    if _WP['key'] == key and _WP['img'] is not None:
        return _WP['img']

    img = None
    if p and os.path.isfile(p):
        try:
            img = Image.open(p).convert('RGB')
        except Exception:
            img = None
    if img is None:
        img = Image.new('RGB', (max(w, 1), max(h, 1)), background_color())

    iw, ih = img.size
    scale = max(w / iw, h / ih)
    nw, nh = max(int(iw * scale), 1), max(int(ih * scale), 1)
    img = img.resize((nw, nh), Image.LANCZOS)
    left, top = (nw - w) // 2, (nh - h) // 2
    img = img.crop((left, top, left + w, top + h))

    _WP['key'] = key
    _WP['img'] = img
    return img


# ---------------------------------------------------------------- 卡片尺寸
def music_widget_rect(cfg):
    from desklayout import widget_box
    return widget_box(APP_DIR, 'music')


# ---------------------------------------------------------------- 图标提取
IMG_RE = r'[A-Za-z]:[\\/][^\x00-\x1f]{2,}\.(?:exe|lnk|bat|cmd|url|msc|cpl)'


def lnk_target(lnk):
    """从 .lnk 二进制里找目标路径（UTF-16LE / GBK / ASCII 三种编码都试）。"""
    try:
        data = open(lnk, 'rb').read()
    except Exception:
        return None
    fb = None
    for enc in ('utf-16-le', 'gbk', 'latin-1'):
        for m in re.findall(IMG_RE, data.decode(enc, errors='ignore')):
            m = m.replace('/', '\\')
            if os.path.isfile(m):
                return m
            if fb is None:
                fb = m
    return fb


def _resource_map(pe):
    out = {}
    if not hasattr(pe, 'DIRECTORY_ENTRY_RESOURCE'):
        return out
    for rt in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        if rt.id is None or not hasattr(rt, 'directory'):
            continue
        bucket = out.setdefault(rt.id, {})
        for nm in rt.directory.entries:
            if not hasattr(nm, 'directory'):
                continue
            for lg in nm.directory.entries:
                if not hasattr(lg, 'data'):
                    continue
                try:
                    bucket[nm.id] = pe.get_data(lg.data.struct.OffsetToData,
                                                lg.data.struct.Size)
                except Exception:
                    pass
    return out


def _extract_icon_raw(exe):
    """返回 exe 里最大的图标：(bytes, 'png'|'ico') 或 None。"""
    # pefile 是纯 Python 大包，只在"Shell 拿不到图标"这条备用路径上才需要，
    # 开机时没必要为它付费 —— 用哨兵值保证只尝试导入一次。
    global _PEFILE
    if _PEFILE is _UNLOADED:
        try:
            import pefile
            _PEFILE = pefile
        except ImportError:
            _PEFILE = None
    pefile = _PEFILE
    if not pefile or not os.path.isfile(exe):
        return None
    try:
        pe = pefile.PE(exe, fast_load=True)
        pe.parse_data_directories(
            directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
    except Exception:
        return None
    res = _resource_map(pe)
    groups, icons = res.get(14, {}), res.get(3, {})
    if not groups or not icons:
        return None

    best = None
    for g in groups.values():
        if len(g) < 6:
            continue
        cnt = struct.unpack('<H', g[4:6])[0]
        for i in range(cnt):
            off = 6 + i * 14
            if off + 14 > len(g):
                break
            w, h, cc, rsv = struct.unpack('<BBBB', g[off:off + 4])
            planes, bits = struct.unpack('<HH', g[off + 4:off + 8])
            size, nid = struct.unpack('<IH', g[off + 8:off + 14])
            w, h = w or 256, h or 256
            if nid not in icons:
                continue
            if best is None or w * h > best[0]:
                best = (w * h, w, h, planes or 1, bits or 32, nid)

    if not best:
        return None
    _, w, h, planes, bits, nid = best
    raw = icons[nid]
    if raw[:4] == b'\x89PNG':
        return raw, 'png'
    hdr = struct.pack('<HHH', 0, 1, 1)
    ent = struct.pack('<BBBBHHII', w % 256, h % 256, 0, 0,
                      planes, bits, len(raw), 22)
    return hdr + ent + raw, 'ico'


# ---------------------------------------------------------------- Shell 图标
def _hbitmap_to_image(hbm):
    """HBITMAP(32bpp) → PIL Image（RGBA）。失败返回 None。"""
    from PIL import Image
    import ctypes
    from ctypes import wintypes

    gdi32, user32 = ctypes.windll.gdi32, ctypes.windll.user32

    class BITMAP(ctypes.Structure):
        _fields_ = [('bmType', wintypes.LONG), ('bmWidth', wintypes.LONG),
                    ('bmHeight', wintypes.LONG), ('bmWidthBytes', wintypes.LONG),
                    ('bmPlanes', wintypes.WORD), ('bmBitsPixel', wintypes.WORD),
                    ('bmBits', ctypes.c_void_p)]

    class BMIH(ctypes.Structure):
        _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
                    ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
                    ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                    ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
                    ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
                    ('biClrImportant', wintypes.DWORD)]

    bmp = BITMAP()
    if not gdi32.GetObjectW(hbm, ctypes.sizeof(BITMAP), ctypes.byref(bmp)):
        return None
    w, h = bmp.bmWidth, abs(bmp.bmHeight)
    if w <= 0 or h <= 0 or w * h > 4096 * 4096:
        return None
    bmi = BMIH()
    bmi.biSize = ctypes.sizeof(BMIH)
    bmi.biWidth = w
    bmi.biHeight = -h          # 从上往下
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0      # BI_RGB
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = user32.GetDC(0)
    try:
        if not gdi32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(bmi), 0):
            return None
    finally:
        user32.ReleaseDC(0, hdc)
    # frombytes 会拷贝数据；frombuffer 共享内存，buf 被回收后会堆损坏
    return Image.frombytes('RGBA', (w, h), buf.raw, 'raw', 'BGRA', 0, 1)


def shell_icon_raw(path, size=96):
    """向 Windows Shell 要和资源管理器一致的图标，返回 PIL Image 或 None。

    走 SHCreateItemFromParsingName + IShellItemImageFactory::GetImage，
    lnk / 商店应用 / 任意文件类型 / 文件夹通吃，不需要自己解析。
    """
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    gdi32 = ctypes.windll.gdi32

    class GUID(ctypes.Structure):
        _fields_ = [('Data1', wintypes.DWORD), ('Data2', wintypes.WORD),
                    ('Data3', wintypes.WORD), ('Data4', ctypes.c_ubyte * 8)]

    class SIZE(ctypes.Structure):
        _fields_ = [('cx', wintypes.LONG), ('cy', wintypes.LONG)]

    ole32.CoInitializeEx(None, 2)   # 已初始化时会失败，无所谓

    # IShellItemImageFactory {BCC18B79-BA16-442F-80C4-8A59C30C463B}
    iid = GUID(0xBCC18B79, 0xBA16, 0x442F,
               (0x80, 0xC4, 0x8A, 0x59, 0xC3, 0x0C, 0x46, 0x3B))
    factory = ctypes.c_void_p()
    hr = shell32.SHCreateItemFromParsingName(str(path), None,
                                             ctypes.byref(iid),
                                             ctypes.byref(factory))
    if hr != 0 or not factory:
        return None
    try:
        # vtable：0/1/2 是 IUnknown 三个，GetImage 是第 3 个（也是唯一一个）
        vtbl = ctypes.cast(factory, ctypes.POINTER(ctypes.c_void_p)).contents.value
        proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, SIZE,
                                   ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))
        get_image = proto(ctypes.cast(vtbl + 3 * ctypes.sizeof(ctypes.c_void_p),
                                      ctypes.POINTER(ctypes.c_void_p)).contents.value)
        hbm = ctypes.c_void_p()
        hr = get_image(factory, SIZE(size, size), 4, ctypes.byref(hbm))  # 4=ICONONLY
        if hr != 0 or not hbm:
            return None
        try:
            return _hbitmap_to_image(hbm)
        finally:
            gdi32.DeleteObject(hbm)
    finally:
        proto2 = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
        release = proto2(ctypes.cast(vtbl + 2 * ctypes.sizeof(ctypes.c_void_p),
                                     ctypes.POINTER(ctypes.c_void_p)).contents.value)
        release(factory)   # IUnknown::Release


def _fallback_icon():
    from PIL import Image, ImageDraw
    im = Image.new('RGBA', (256, 256), (90, 100, 115, 255))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((30, 40, 226, 216), radius=22, fill=(235, 240, 246, 255))
    return im


def _bytes_to_image(raw, kind):
    from PIL import Image
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        return im.convert('RGBA')
    except Exception:
        return None


def _image_file_icon(path):
    """直接打开图片型图标文件（.ico 取最大的一帧），失败返回 None。"""
    from PIL import Image
    try:
        im = Image.open(path)
        ico = getattr(im, 'ico', None)
        if ico is not None:                      # .ico 里通常塞了好几种尺寸
            sizes = ico.sizes()
            if sizes:
                im = ico.getimage(max(sizes, key=lambda s: s[0] * s[1]))
        im.load()
        return im.convert('RGBA')
    except Exception:
        return None


def url_icon_target(path):
    """读 .url 快捷方式里的 IconFile= / IconIndex=，返回 (路径或None, 索引)。

    Steam 游戏的桌面快捷方式就是 .url：真正的应用图标写在 IconFile 里
    （指向 steam/games/xxx.ico），问 Shell 只能拿到Steam的图标。
    """
    if os.path.splitext(path)[1].lower() != '.url':
        return None, 0
    try:
        raw = open(path, 'rb').read()
    except Exception:
        return None, 0
    txt = ''
    for enc in ('utf-16-le', 'utf-8', 'gbk', 'latin-1'):
        try:
            s = raw.decode(enc)
        except Exception:
            continue
        if 'IconFile=' in s:
            txt = s
            break
    if not txt:
        return None, 0
    tgt, idx = None, 0
    for line in txt.splitlines():
        s = line.strip()
        low = s.lower()
        if low.startswith('iconfile='):
            tgt = s.split('=', 1)[1].strip()
        elif low.startswith('iconindex='):
            try:
                idx = int(s.split('=', 1)[1].strip())
            except Exception:
                idx = 0
    return (tgt or None), idx


def raw_icon_for(path):
    """给定一个文件/文件夹，返回其图标 PIL Image（未缩放）。

    优先向 Shell 要和桌面完全一致的图标；要不到高清版再走 PE 提取；
    最后才是灰块兜底。
    """
    # 0. 系统入口项（此电脑/回收站等虚拟项）
    if is_link(path):
        t = link_target(path)
        if t:
            im = shell_icon_raw(t, size=256)
            if im:
                return im

    # 0.5 .url 快捷方式：图标写在文件内部的 IconFile= 里
    #     （Steam 游戏快捷方式尤其如此，问 Shell 只会拿到steam的图标）
    if os.path.splitext(path)[1].lower() == '.url':
        tgt, _idx = url_icon_target(path)
        if tgt and os.path.isfile(tgt):
            im = _image_file_icon(tgt)
            if im:
                return im
            im = shell_icon_raw(tgt, size=256)   # IconFile 指向 exe/dll 时交给 Shell
            if im:
                return im

    # 1. Shell 图标（lnk / 商店应用 / 任意文件类型 / 文件夹通吃），要 256 高清版
    im = shell_icon_raw(path, size=256)
    if im:
        return im

    target = path
    if os.path.splitext(path)[1].lower() == '.lnk':
        t = lnk_target(path)
        if t and os.path.isfile(t):
            target = t

    if os.path.isfile(target):
        got = _extract_icon_raw(target)
        if got:
            im = _bytes_to_image(*got)
            if im:
                return im

    got = _extract_icon_raw(SHELL32)
    if got:
        im = _bytes_to_image(*got)
        if im:
            return im

    # 2. Shell 32px 兜底（比灰块强）
    im = shell_icon_raw(path, size=32)
    if im:
        return im
    return _fallback_icon()


def _normalize_icon(im, size):
    """裁掉图标四周的透明边距，让内容铺满整个格子。

    有些图标画布自带大片透明边（或被 Shell 居中放在大画布里），
    直接缩放会显得比别的图标小；统一裁边后所有图标视觉一样大。
    """
    from PIL import Image
    try:
        a = im.getchannel('A')
        # Preserve artwork touching the canvas edge and the original aspect ratio.
        bbox = a.point(lambda v: 255 if v >= 80 else 0).getbbox()
    except Exception:
        bbox = None
    if bbox:
        im = im.crop(bbox)
    w, h = im.size
    if w <= 0 or h <= 0:
        return Image.new('RGBA', (size, size), (0, 0, 0, 0))
    scale = size / max(w, h)
    if abs(scale - 1.0) > 0.001:
        im = im.resize((max(1, round(w * scale)), max(1, round(h * scale))),
                       Image.LANCZOS)
    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    out.alpha_composite(im, ((size - im.width) // 2, (size - im.height) // 2))
    return out


def _blank_document(im):
    """Detect an empty bitmap or the generic white document returned by Shell."""
    from PIL import ImageChops
    r,g,b,a = im.split()
    bounds = a.point(lambda v: 255 if v >= 80 else 0).getbbox()
    if not bounds:
        return True
    x,y,right,bottom = bounds
    if not .70 < (right-x)/(bottom-y) < .80:
        return False
    return (ImageChops.difference(r,g).getextrema()[1] <= 8 and
            ImageChops.difference(g,b).getextrema()[1] <= 8 and
            sum(r.histogram()[235:]) > .55*(right-x)*(bottom-y))


def icon_for(path, size):
    """Render once at display size. Never cache a transient blank document."""
    from PIL import Image
    def filename(version, side):
        token = f'{version}|{os.path.abspath(path)}|{side}'
        return os.path.join(CACHE_DIR, hashlib.md5(token.encode('utf-8')).hexdigest()+'.png')

    def read(file):
        try:
            with Image.open(file) as source:
                icon = source.convert('RGBA')
            if not _blank_document(icon):
                return icon
        except (OSError, ValueError):
            pass

    try:
        stamp = os.stat(path).st_mtime_ns
    except OSError:
        stamp = 0
    cache = filename(f'v8-{stamp}',size)
    im = read(cache)
    if im is not None and im.size == (size,size):
        return im
    im = raw_icon_for(path)
    if _blank_document(im):
        if os.fspath(path).lower().endswith('.lnk'):
            target = lnk_target(path)
            if target and os.path.isfile(target):
                other = shell_icon_raw(target,size=256)
                if other is not None and not _blank_document(other):
                    return _normalize_icon(other,size)
        for old_size in (72,64,58,48,40,32):
            previous = read(filename('v6',old_size))
            if previous is not None:
                return _normalize_icon(previous,size)
        return _normalize_icon(_fallback_icon(),size)
    im = _normalize_icon(im,size)
    try:
        im.save(cache)
    except OSError:
        pass
    return im


# ---------------------------------------------------------------- 绘图辅助
def rounded_mask(size, radius):
    from PIL import Image, ImageDraw
    m = Image.new('L', size, 0)
    ImageDraw.Draw(m).rounded_rectangle(
        (0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return m


# ---------------------------------------------------------------- 删除
def trash(path):
    """把文件/文件夹送进回收站（可还原）。失败返回 False。

    以前「清空文件夹」是直接 os.remove，删了就找不回来 —— 这里统一改成走回收站。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [('hwnd', wintypes.HWND),
                        ('wFunc', wintypes.UINT),
                        ('pFrom', wintypes.LPCWSTR),
                        ('pTo', wintypes.LPCWSTR),
                        ('fFlags', ctypes.c_uint16),
                        ('fAnyOperationsAborted', wintypes.BOOL),
                        ('hNameMappings', ctypes.c_void_p),
                        ('lpszProgressTitle', wintypes.LPCWSTR)]

        FO_DELETE = 3
        FOF_ALLOWUNDO = 0x0040          # 送回收站而不是直接抹掉
        FOF_NOCONFIRMATION = 0x0010     # 确认框是我们自己弹的
        FOF_SILENT = 0x0004
        FOF_NOERRORUI = 0x0400
        buf = ctypes.create_unicode_buffer(str(path) + '\0')   # 路径要双 \0 结尾
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = ctypes.cast(buf, wintypes.LPCWSTR)
        op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION |
                     FOF_SILENT | FOF_NOERRORUI)
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return res == 0 and not op.fAnyOperationsAborted
    except Exception:
        return False


# ---------------------------------------------------------------- 系统入口
# 桌面的系统图标（此电脑/回收站等）是虚拟项，不是真实文件，没法拖进文件夹。
# 做法：在文件夹目录里放一个 .dflink 小文件，内容是 shell: 命令，
# ---------------------------------------------------------------- 已安装软件
# 「电脑上装了什么软件」= 开始菜单里的快捷方式（当前用户一份 + 所有用户一份）。
# 卸载器、帮助文档、官网链接不是软件，按关键词滤掉。
_APP_DIRS = (
    os.path.join(os.environ.get('APPDATA', ''),
                 r'Microsoft\Windows\Start Menu\Programs'),
    os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'),
                 r'Microsoft\Windows\Start Menu\Programs'),
)
_APP_SKIP = ('uninstall', 'uninst', '卸载', 'remove', 'help', '帮助',
             'readme', '说明', '手册', 'manual', 'documentation', 'docs',
             'website', '官网', '主页', 'license', '许可', 'changelog',
             'release notes', '更新日志', 'faq')
# Windows 自带的系统工具/管理入口不算"装的软件"，按所在目录和名字滤掉
_APP_SKIP_DIR = ('system tools', '系统工具', 'administrative tools',
                 '管理工具', 'windows 管理工具', 'accessories', '附件',
                 'startup', '启动', 'windows powershell', 'windows 系统',
                 'windows kits', 'windows easy transfer')
_APP_SKIP_NAME = ('control panel', '控制面板', 'command prompt', '命令提示符',
                  'powershell', '运行', 'run', 'task manager', '任务管理器',
                  'file explorer', '文件资源管理器', 'settings', '设置',
                  # Windows 辅助功能 / 管理工具（系统自带，不算装的软件）
                  'administrative tools', '管理工具', 'magnify', 'narrator',
                  'on-screen keyboard', 'voice access', 'voiceaccess',
                  'livecaptions', 'live captions', 'ease of access', '轻松使用',
                  # 大型软件自带的子工具/配置器
                  'config file', '参照管理器', '标准批处理检查器',
                  '附着数字签名', '从早期版本进行移植', '配置工具', '软件市场')


def collect_app_links():
    """扫开始菜单收集软件快捷方式，返回 [(lnk路径, 软件名)]。

    按快捷方式指向的目标程序去重（同一个软件在开始菜单里常有多份入口），
    同名的也只留一份；卸载器 / 帮助 / 官网链接一律跳过。
    """
    seen_t, seen_n, out = set(), set(), []
    for root in _APP_DIRS:
        if not os.path.isdir(root):
            continue
        for dp, _dn, fn in os.walk(root):
            dlow = dp.lower()
            if any(k in dlow for k in _APP_SKIP_DIR):
                continue
            for f in fn:
                if not f.lower().endswith('.lnk'):
                    continue
                low = f.lower()
                if any(k in low for k in _APP_SKIP):
                    continue
                if any(k in low for k in _APP_SKIP_NAME):
                    continue
                name = f[:-4]
                if name.lower() in seen_n:
                    continue
                src = os.path.join(dp, f)
                # 目标解析不出来（商店应用常见）就退回用路径本身去重
                tgt = (lnk_target(src) or '').lower() or src.lower()
                if tgt in seen_t:
                    continue
                seen_t.add(tgt)
                seen_n.add(name.lower())
                out.append((src, name))
    out.sort(key=lambda t: t[1].lower())
    return out


# ---------------------------------------------------------------- 原生右键菜单
def show_shell_menu(hwnd, path, x, y):
    """Return rename/delete to the owner. Let Explorer handle all other verbs."""
    import ctypes
    from ctypes import (wintypes, POINTER, byref, c_void_p, c_long, c_int,
                        c_ulong)

    shell32 = ctypes.windll.shell32
    ole32 = ctypes.windll.ole32
    user32 = ctypes.windll.user32
    P = ctypes.sizeof(c_void_p)

    class GUID(ctypes.Structure):
        _fields_ = [('Data1', wintypes.DWORD), ('Data2', wintypes.WORD),
                    ('Data3', wintypes.WORD), ('Data4', ctypes.c_ubyte * 8)]

    class CMINVOKECOMMANDINFO(ctypes.Structure):
        _fields_ = [('cbSize', wintypes.DWORD), ('fMask', wintypes.DWORD),
                    ('hwnd', wintypes.HWND),
                    ('lpVerb', c_void_p),           # 命令号当"资源 id"传
                    ('lpParameters', wintypes.LPCWSTR),
                    ('lpDirectory', wintypes.LPCWSTR),
                    ('nShow', c_int), ('dwHotKey', wintypes.DWORD),
                    ('hIcon', wintypes.HANDLE)]

    # 显式声明参数类型：不声明的话传 None / 长整数会转换失败
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.CreatePopupMenu.argtypes = []
    user32.TrackPopupMenuEx.restype = wintypes.BOOL
    user32.TrackPopupMenuEx.argtypes = [wintypes.HMENU, wintypes.UINT,
                                        c_int, c_int, wintypes.HWND, c_void_p]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.DestroyMenu.argtypes = [wintypes.HMENU]

    def slot(obj, idx, *argtypes):
        """取 COM 对象 vtable 里第 idx 个方法（0/1/2 是 IUnknown 三件套）。"""
        vtbl = ctypes.cast(obj, POINTER(c_void_p)).contents.value
        addr = ctypes.cast(vtbl + idx * P, POINTER(c_void_p)).contents.value
        return ctypes.WINFUNCTYPE(c_long, c_void_p, *argtypes)(addr)

    # IShellFolder {000214E6-...} / IContextMenu {000214E4-...}
    iid_sf = GUID(0x000214E6, 0x0000, 0x0000,
                  (0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46))
    iid_cm = GUID(0x000214E4, 0x0000, 0x0000,
                  (0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x46))
    shell32.SHGetDesktopFolder.restype = c_long
    shell32.SHGetDesktopFolder.argtypes = [POINTER(c_void_p)]
    shell32.SHBindToParent.restype = c_long
    shell32.SHBindToParent.argtypes = [c_void_p, POINTER(GUID),
                                       POINTER(c_void_p), POINTER(c_void_p)]
    ole32.CoTaskMemFree.argtypes = [c_void_p]

    initialized = ole32.CoInitializeEx(None, 2) >= 0
    desktop, parent, cm, pidl, rel = (c_void_p(), c_void_p(), c_void_p(),
                                      c_void_p(), c_void_p())
    hmenu = None
    try:
        hr = shell32.SHGetDesktopFolder(byref(desktop))
        if hr != 0 or not desktop.value:
            return False
        # 路径 → PIDL（Shell 内部给每个文件发的"身份证"）
        eaten, attrs = c_ulong(0), c_ulong(0)
        parse = slot(desktop, 3, wintypes.HWND, c_void_p, wintypes.LPCWSTR,
                     POINTER(c_ulong), POINTER(c_void_p), POINTER(c_ulong))
        hr = parse(desktop, None, None, str(path),
                   byref(eaten), byref(pidl), byref(attrs))
        if hr != 0 or not pidl.value:
            return False
        # PIDL → 它所在的文件夹 + 相对编号，再向那个文件夹要右键菜单。
        # （直接问文件自己要菜单在本机返回 E_NOTIMPL，只能走"问它爸爸"这条路）
        hr = shell32.SHBindToParent(pidl, byref(iid_sf), byref(parent),
                                    byref(rel))
        if hr != 0 or not parent.value:
            return False
        arr = (c_void_p * 1)(rel.value)
        getui = slot(parent, 10, wintypes.HWND, wintypes.UINT,
                     POINTER(c_void_p * 1), POINTER(GUID),
                     POINTER(c_ulong), POINTER(c_void_p))
        hr = getui(parent, None, 1, byref(arr), byref(iid_cm), None, byref(cm))
        if hr != 0 or not cm.value:
            return False

        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return False
        # CMF_EXPLORE(4) = 按资源管理器的口径出菜单
        query = slot(cm, 3, wintypes.HMENU, wintypes.UINT, wintypes.UINT,
                     wintypes.UINT, wintypes.UINT)
        base, top = 1, 0x7000
        hr = query(cm, hmenu, 0, base, top, 4 | 0x10)  # CMF_CANRENAME
        if hr < 0:
            return False

        # 菜单弹出前必须把所属窗口提到前台，否则点空白处菜单不消失
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        flags = 0x0100 | 0x0000 | 0x0002      # TPM_RETURNCMD|LEFTALIGN|RIGHTBUTTON
        uid = user32.TrackPopupMenuEx(hmenu, flags, int(x), int(y),
                                      wintypes.HWND(hwnd), None)
        if uid:
            # Explorer delegates rename to its folder view. Handle it here,
            # and require a recoverable delete even with Shift held.
            verb = ctypes.create_unicode_buffer(128)
            command = slot(cm, 5, ctypes.c_size_t, wintypes.UINT, c_void_p,
                           c_void_p, wintypes.UINT)
            if command(cm, uid-base, 4, None, verb, len(verb)) >= 0:
                action = verb.value.lower()
                if action in ('delete','rename'):
                    return action
            ci = CMINVOKECOMMANDINFO()
            ci.cbSize = ctypes.sizeof(CMINVOKECOMMANDINFO)
            ci.hwnd = wintypes.HWND(hwnd)
            ci.lpVerb = c_void_p(uid - base)   # 命令号（不是字符串 verb）
            ci.nShow = 1                       # SW_SHOWNORMAL
            slot(cm, 4, POINTER(CMINVOKECOMMANDINFO))(cm, byref(ci))
        return True
    except Exception:
        return False
    finally:
        if hmenu:
            user32.DestroyMenu(hmenu)
        for obj in (cm, parent, desktop):
            if obj is not None and obj.value:      # 只对真正拿到的对象 Release
                try:
                    slot(obj, 2)(obj)
                except Exception:
                    pass
        if pidl is not None and pidl.value:
            try:
                ole32.CoTaskMemFree(pidl)
            except Exception:
                pass

        if initialized:
            ole32.CoUninitialize()

# 图标向 Shell 要、打开交给 explorer，桌面上原来的图标不受影响。
LINK_EXT = '.dflink'
SPECIALS = {
    '此电脑': 'shell:MyComputerFolder',
    '回收站': 'shell:RecycleBinFolder',
    '控制面板': 'shell:ControlPanelFolder',
    '网络': 'shell:NetworkPlacesFolder',
    '下载': 'shell:Downloads',
    '文档': 'shell:Personal',
}


def is_link(path):
    return os.path.splitext(path)[1].lower() == LINK_EXT


def link_target(path):
    """读 .dflink 里的 shell: 命令。"""
    if not is_link(path):
        return None
    try:
        with open(path, encoding='utf-8') as f:
            t = f.readline().strip()
        return t or None
    except Exception:
        return None


# ---------------------------------------------------------------- 桌面系统图标
# Windows 的"桌面图标设置"其实就是注册表里这几个开关：
# HKCU\...\Explorer\HideDesktopIcons\NewStartPanel 下，值为 1=隐藏，0/不存在=显示
SYS_ICONS = {
    '此电脑': '{20D04FE0-3AEA-1069-A2D8-08002B30309D}',
    '回收站': '{645FF040-5081-101B-9F08-00AA002F954E}',
    '网络': '{F02C1A0D-BE21-4350-88B0-7367FC96EF3C}',
}
_HIDE_KEY = r'Software\Microsoft\Windows\CurrentVersion\Explorer' \
            r'\HideDesktopIcons\NewStartPanel'


def sysicon_shown(name):
    """该桌面系统图标当前是否显示（True=显示）。"""
    guid = SYS_ICONS.get(name)
    if not guid:
        return None
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _HIDE_KEY)
        v, _t = winreg.QueryValueEx(k, guid)
        winreg.CloseKey(k)
        return int(v) == 0
    except FileNotFoundError:
        return True            # 键/值不存在 = 默认显示
    except Exception:
        return None


def set_sysicon(name, show):
    """显示/隐藏某个桌面系统图标，并让资源管理器立即刷新。"""
    guid = SYS_ICONS.get(name)
    if not guid:
        return False
    try:
        k = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _HIDE_KEY, 0,
                               winreg.KEY_SET_VALUE)
        winreg.SetValueEx(k, guid, 0, winreg.REG_DWORD, 0 if show else 1)
        winreg.CloseKey(k)
        refresh_desktop()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- 开机自启
RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'PC桌面安卓风格文件夹'   # 任务管理器"启动"里显示的名字
APP_NAME = 'PC桌面安卓风格文件夹'
APP_ID = 'Goodman.DeskFolder.PCFolder'   # Windows 通知的应用标识


def setup_appid():
    """给通知注册应用名：没有这一步，Windows 通知横幅会显示"Python"。

    1) 给当前进程设 AppUserModelID（必须在 QApplication 创建之前）；
    2) 在注册表给这个 ID 登记 DisplayName，通知横幅左上角就会显示 APP_NAME。
    """
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            ctypes.c_wchar_p(APP_ID))
        k = winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            r'Software\Classes\AppUserModelId' + '\\' + APP_ID, 0,
            winreg.KEY_SET_VALUE)
        winreg.SetValueEx(k, 'DisplayName', 0, winreg.REG_SZ, APP_NAME)
        winreg.CloseKey(k)
        return True
    except Exception:
        return False


def start_command():
    """开机启动时执行的命令（用 pythonw，不会有黑窗口）。"""
    if getattr(sys, 'frozen', False):
        # 打包后的单文件 exe：开机直接跑 exe 本身即可
        return f'"{sys.executable}"'
    exe = sys.executable
    if exe.lower().endswith('python.exe'):
        exe = exe[:-len('python.exe')] + 'pythonw.exe'
    main_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'main.py')
    return f'"{exe}" "{main_py}"'


def autostart_enabled():
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY)
        v, _t = winreg.QueryValueEx(k, RUN_NAME)
        winreg.CloseKey(k)
        return bool(v)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_autostart(on):
    try:
        if on:
            k = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                   winreg.KEY_SET_VALUE)
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, start_command())
            winreg.CloseKey(k)
        else:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                               winreg.KEY_SET_VALUE)
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass
            winreg.CloseKey(k)
        return True
    except Exception:
        return False


def refresh_desktop():
    """通知系统设置已变更，让桌面图标立刻更新（不用重启资源管理器）。"""
    try:
        import ctypes
        from ctypes import wintypes
        user32, shell32 = ctypes.windll.user32, ctypes.windll.shell32
        SHCNE_ASSOCCHANGED = 0x08000000
        SHCNF_IDLIST = 0x0000
        shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
        res = wintypes.DWORD()
        user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, 0,   # HWND_BROADCAST / WM_SETTINGCHANGE
                                   0x0002, 3000, ctypes.byref(res))  # SMTO_ABORTIFHUNG
    except Exception:
        pass


def write_link(directory, name, target):
    """写一个系统入口项，返回文件路径。"""
    p = os.path.join(directory, name + LINK_EXT)
    with open(p, 'w', encoding='utf-8') as f:
        f.write(target)
    return p


def display_name(path):
    n = os.path.basename(path.rstrip('\\'))
    if is_link(path):
        return n[:-len(LINK_EXT)]
    for ext in ('.lnk', '.exe', '.url', '.bat', '.cmd'):
        if n.lower().endswith(ext):
            return n[:-len(ext)]
    return n


def list_items(directory):
    """列出文件夹目录里的项目，按名称排序，返回 [(path, name)]。"""
    if not os.path.isdir(directory):
        return []
    out = []
    for n in sorted(os.listdir(directory)):
        if n.startswith('.'):
            continue
        p = os.path.join(directory, n)
        out.append((p, display_name(p)))
    return out
