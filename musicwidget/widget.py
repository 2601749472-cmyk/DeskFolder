# -*- coding: utf-8 -*-
"""MusicPlayer2 桌面小部件：手机风格的音乐卡片，常驻桌面层。

数据来源不是读 MusicPlayer2 内部，而是问 Windows 要：
系统有一层「媒体会话」(SMTC) 接口，任何播放器只要支持媒体键（MusicPlayer2 支持），
就会把自己的歌名/歌手/专辑/封面/播放进度/播放状态登记上去。
本程序读这份登记来显示，发指令（播放/暂停/上一首/下一首/跳转）来控制。
好处：不碰播放器本体、它升级了也不影响、换别的播放器（网易云等）同样能用。
"""
import ctypes
import re
import os
import subprocess
import sys
import threading
import time
import asyncio



# 单实例保护：必须在 import Qt 之前创建互斥量（同 DeskFolder 的教训）。
# 否则二次启动会先创建一个僵尸实例再退出，占着系统媒体接口。
# 用 use_last_error=True 才能可靠拿到 GetLastError（ERROR_ALREADY_EXISTS=183）。
_K32 = ctypes.WinDLL('kernel32', use_last_error=True)


def _already_running():
    try:
        _K32.CreateMutexW(None, False, 'MusicWidget-SingleInstance-v1')
        return ctypes.get_last_error() == 183
    except Exception:
        return False


# MUSICWIDGET_ALLOW_MULTI=1：开发时离屏渲染用，正常启动别设
if not os.environ.get('MUSICWIDGET_ALLOW_MULTI') and _already_running():
    sys.exit(0)

from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, pyqtSignal, QObject
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QPainter, QPainterPath,
                         QPen, QPixmap)
from PyQt6.QtWidgets import QApplication, QMenu, QWidget, QFileDialog

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'deskfolder'))
import desklayout as layout
from cardfocus import FocusReceiver
from deskstore import read_json, write_json

# ---------------------------------------------------------------- Windows 常量
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
WM_SYSCOMMAND = 0x0112
SC_MINIMIZE = 0xF020
GWLP_WNDPROC = -4
WNDPROC_CB = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p,
                                ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)

# ---------------------------------------------------------------- 视觉参数
CARD_H = 126            # 卡片本体高（按 scale 缩放）
DESKFOLDER_CFG = os.path.join(os.environ.get('LOCALAPPDATA', '.'), 'DeskFolder',
                              'config.json')
# 日志/心跳写到数据目录：打包成 exe 后 __file__ 在临时解包目录里，
# 写那儿每次启动都会丢，也翻不到。
LOG_DIR = os.path.dirname(DESKFOLDER_CFG)
try:
    os.makedirs(LOG_DIR, exist_ok=True)
except Exception:
    pass


def desk_cfg():
    """桌面那套布局配置（grid/origin/edge/folders/memo…），读不到给空字典。"""
    try:
        return read_json(DESKFOLDER_CFG, required=('folders',))
    except (ValueError, OSError):
        return {}


def memo_width():
    return layout.memo_size(desk_cfg())[0]


GW_HWNDNEXT = 2
HWND_BOTTOM = 1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10


class _RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


_U32 = ctypes.windll.user32
_U32.GetTopWindow.restype = ctypes.c_void_p
_U32.GetWindow.restype = ctypes.c_void_p
_U32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
_U32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
_U32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
_U32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]


def _hit(a, b):
    """两个 (x, y, w, h) 是否相交。"""
    return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and
            a[1] < b[1] + b[3] and b[1] < a[1] + a[3])


def _enum_titled_windows(titles, extra=0):
    """枚举顶层窗口 → [(z序, hwnd, (x,y,w,h))]，只留标题命中的和 extra 那个。

    z 序 0 = 最上面。跨进程拿不到 QWidget，只能按窗口标题认人（卡片的窗口标题
    就是文件夹名 / 「备忘录」）。
    """
    out = []
    h = _U32.GetTopWindow(None)
    z = 0
    while h:
        buf = ctypes.create_unicode_buffer(96)
        _U32.GetWindowTextW(h, buf, 96)
        if buf.value in titles or h == extra:
            r = _RECT()
            if _U32.GetWindowRect(h, ctypes.byref(r)):
                out.append((z, h, (r.left, r.top,
                                   r.right - r.left, r.bottom - r.top)))
        h = _U32.GetWindow(h, GW_HWNDNEXT)
        z += 1
    return out


def _send_bottom(hwnd):
    _U32.SetWindowPos(hwnd, ctypes.c_void_p(HWND_BOTTOM), 0, 0, 0, 0,
                      SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)


_ZG_LOG = os.path.join(LOG_DIR, 'musicwidget-zg.log')


def _zg_log(msg):
    """守护触发记录（排查用）。"""
    try:
        with open(_ZG_LOG, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%m-%d %H:%M:%S ') + msg + '\n')
    except Exception:
        pass


PAD = 16
COVER = 86
COLOR_TEXT = QColor(27, 27, 27)
COLOR_SUB = QColor(120, 114, 105)
COLOR_ACCENT = QColor(245, 164, 41)          # 与桌面文件夹/备忘录同一套橙
CFG_PATH = os.path.join(os.environ.get('LOCALAPPDATA', '.'), 'DeskFolder',
                        'musicwidget.json')
# Match session identities, never window titles or global media keys.
PLAYERS = {
    'musicplayer2': ('MusicPlayer2', 'musicplayer2'),
    'cloudmusic': ('网易云音乐', 'cloudmusic', 'neteasecloudmusic', '网易云音乐'),
    'qqmusic': ('QQ音乐', 'qqmusic', 'tencentqqmusic'),
    'kugou': ('酷狗音乐', 'kugou', 'kugoumusic'),
    'kwmusic': ('酷我音乐', 'kwmusic', 'kuwo'),
    'spotify': ('Spotify', 'spotify', 'spotifyabspotifymusic'),
    'foobar2000': ('foobar2000','foobar2000'),
    'aimp': ('AIMP','aimp'),
}

def stem(path):
    return os.path.splitext(os.path.basename(path))[0].casefold()

def matches(path, source, exact=''):
    if not path or not source:
        return False
    if exact:
        return source.casefold() == exact.casefold()
    key = stem(path)
    name = os.path.basename(source).casefold().removesuffix('.exe')
    name = name.split('!')[0].split('_')[0] if '!' in name else name
    return re.sub(r'[^\w]', '', name) in PLAYERS.get(key,(key,)) or name == key

def installed_players():
    paths = []
    try:
        cmd = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | Select-Object -ExpandProperty AppID"
        apps = subprocess.check_output(['powershell.exe','-NoProfile','-Command',cmd],
                                       creationflags=0x08000000, timeout=10, encoding='utf8')
        paths.extend(apps.splitlines())
    except (OSError,subprocess.SubprocessError,UnicodeError):
        pass
    return {stem(x): x for x in paths if x.lower().endswith('.exe')
            and stem(x) in PLAYERS and os.path.isfile(x)}


def _ival(x):
    """WinRT 枚举转 int（有的版本给 IntEnum，有的给对象）。"""
    return int(getattr(x, 'value', x))


# ---------------------------------------------------------------- 后台取数
class MediaWorker(QObject):
    """独立线程里跑 asyncio，定时问系统要播放状态，通过信号送回界面线程。"""
    updated = pyqtSignal(dict)
    discovered = pyqtSignal(dict)

    def __init__(self):
        super().__init__()
        self._loop = None
        self._ready = threading.Event()
        self.binding = ('','')
        self.sources = ()
        self._session = None
        self._last_props = None      # (title, artist, album) 用来判断要不要重读封面
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        threading.Thread(target=lambda: self.discovered.emit(installed_players()),daemon=True).start()
        self._thread.start()
        self._ready.wait(4)

    # -------------------------------------------------- 线程内部
    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_until_complete(self._poll_forever())

    async def _poll_forever(self):
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as Mgr)
        mgr = None
        while True:
            try:
                if mgr is None:
                    mgr = await Mgr.request_async()
                await self._poll_once(mgr)
            except Exception:
                mgr = None                      # 接口抽风就重连一次
                self._session = None
                self.updated.emit({'ok': False, 'binding': self.binding})
            await asyncio.sleep(0.4)

    async def _poll_once(self, mgr):
        binding = self.binding
        sessions = list(mgr.get_sessions())
        self.sources = tuple(sorted({s.source_app_user_model_id for s in sessions if s.source_app_user_model_id}))
        sess = self._pick(sessions, binding)
        if sess is None:
            self._session = None
            self._last_props = None
            self.updated.emit({'ok': False,'binding':binding})
            return
        self._session = sess
        info = await sess.try_get_media_properties_async()
        key = (binding, info.title, info.artist, info.album_title)
        cover = None
        if key != self._last_props:             # 换歌了才重新读封面（省开销）
            self._last_props = key
            cover = await self._read_thumb(info)
        tl = sess.get_timeline_properties()
        pb = sess.get_playback_info()
        self.updated.emit({
            'ok': True, 'binding': binding,
            'app': sess.source_app_user_model_id or '',
            'title': info.title or '',
            'artist': info.artist or '',
            'album': info.album_title or '',
            'pos': tl.position.total_seconds(),
            'dur': tl.end_time.total_seconds(),
            'status': _ival(pb.playback_status),    # 4=播放中 5=暂停
            'cover': cover,                          # None 表示这次没重读
        })

    @staticmethod
    def _pick(sessions, binding):
        path, exact = binding
        candidates = [s for s in sessions if matches(path,s.source_app_user_model_id,exact)]
        return next((s for s in candidates if _ival(s.get_playback_info().playback_status)==4),
                    candidates[0] if candidates else None)

    def _bound_session(self):
        path,exact = self.binding
        s = self._session
        if s is not None and matches(path,s.source_app_user_model_id,exact):
            return s

    @staticmethod
    async def _read_thumb(info):
        try:
            if not info.thumbnail:
                return b''
            stream = await info.thumbnail.open_read_async()
            n = int(stream.size)
            if n <= 0:
                return b''
            from winrt.windows.storage.streams import DataReader
            rd = DataReader(stream)
            await rd.load_async(n)
            buf = bytearray(n)
            rd.read_bytes(buf)
            return bytes(buf)
        except Exception:
            return b''

    # -------------------------------------------------- 界面线程调用
    def cmd(self, name):
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._do_cmd(name,self.binding), self._loop)

    def seek(self, sec):
        if self._loop is None:
            return
        asyncio.run_coroutine_threadsafe(self._do_seek(sec,self.binding), self._loop)

    async def _do_cmd(self, name, binding):
        s = self._bound_session() if binding == self.binding else None
        if s is None:
            return
        try:
            if name == 'play':
                if not await s.try_play_async() and _ival(s.get_playback_info().playback_status)==5:
                    await s.try_toggle_play_pause_async()
            elif name == 'toggle':
                await s.try_toggle_play_pause_async()
            elif name == 'next':
                await s.try_skip_next_async()
            elif name == 'prev':
                await s.try_skip_previous_async()
        except Exception:
            pass

    async def _do_seek(self, sec, binding):
        s = self._bound_session() if binding == self.binding else None
        if s is None:
            return
        try:
            # 这个绑定的时间参数不收 timedelta，要收 100 纳秒为单位的整数刻度
            # （实测 timedelta 会抛 TypeError，整数刻度跳转成功）
            await s.try_change_playback_position_async(int(sec * 10_000_000))
        except Exception:
            pass


# ---------------------------------------------------------------- 小部件窗口
class MusicWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.cfg = self._load_cfg()
        self.scale = float(self.cfg.get('scale', 1.0))
        self.state = {'ok': False, 'title': '', 'artist': '', 'pos': 0.0,
                      'dur': 0.0, 'status': 0}
        self.cover = None                 # QPixmap
        self._pos_base = 0.0              # 上次拿到的进度
        self._pos_at = time.monotonic()   # 拿到进度的时刻（本地插值用）
        self._hover = None                # 当前悬停的按钮：'prev'/'play'/'next'
        self._press = None                # 拖动窗口的起点信息
        self._top = bool(self.cfg.get('on_top', False))
        self._launching = False           # 正在拉起播放器
        self._status = ''                 # 拉起过程中的提示文字
        self._poll = None                 # 等播放器出现的定时器
        self._wait_left = 0
        self._proc = None
        self._player_pid = None
        self._last_key = None             # 上一首的 (歌名, 歌手)，用来判断换歌

        self.setWindowTitle('音乐')
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                            Qt.WindowType.WindowDoesNotAcceptFocus |
                            (Qt.WindowType.WindowStaysOnTopHint if self._top else
                             Qt.WindowType.Widget))
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFixedSize(self.card_w(), self.card_h())

        self.worker = MediaWorker()
        self.players = {}
        self.worker.discovered.connect(self._set_players)
        self.worker.binding = (self.cfg.get('player_path',''), self.cfg.get('session_id',''))
        self.worker.updated.connect(self.on_data)
        self.worker.start()

        self._tick = QTimer(self)          # 进度条本地推进（不必等 0.4s 一次的轮询）
        self._tick.setInterval(250)
        self._tick.timeout.connect(self.update)
        self._tick.start()

        self._place()
        self.show()
        self._publish()
        self._layout_timer = QTimer(self)
        self._layout_timer.timeout.connect(self._check_layout)
        self._layout_timer.start(2000)
        self._focus_receiver = FocusReceiver(self, 'music')
        self._apply_exstyle()
        self._install_no_minimize()
        self._to_bottom()

        # 层级守护：桌面卡片拖动/点击时偶尔会拱到音乐卡片上面，150ms 查一次
        self._titles, self._titles_at = set(), 0.0
        self._zguard = QTimer(self)
        self._zguard.setInterval(80)
        self._zguard.timeout.connect(self._keep_above_cards)
        self._zguard.start()
        _zg_log('start pid=%s' % os.getpid())

    # -------------------------------------------------- 尺寸与位置
    def card_w(self):
        """宽度锁死 = 桌面备忘录卡片宽度，不吃 scale。

        高度暂时还跟着右键「尺寸」走（还没重新排过版，等宽高一起定稿后再统一）。
        """
        return memo_width()

    def card_h(self):
        return int(round(CARD_H * self.scale))

    def s(self, v):
        """按缩放比例换算像素。"""
        return int(round(v * self.scale))

    def radius(self):
        return min(44, min(self.card_w(), self.card_h()) // 4)

    def _load_cfg(self):
        return read_json(CFG_PATH)

    def save_cfg(self):
        write_json(CFG_PATH, self.cfg)

    def _place(self, drag=False):
        cfg = desk_cfg()
        scr = QApplication.primaryScreen().availableGeometry()
        x = int(self.cfg.get('x', scr.right()-self.width()-40))
        y = int(self.cfg.get('y', scr.top()+scr.height()//3))
        target = (self.x(), self.y()) if drag else (x,y)
        area = layout.screen(*target)
        w,h = self.card_w(), self.card_h()
        self.setFixedSize(w,h)
        boxes = layout.main_boxes(cfg)
        pt = layout.place(cfg, area, *target, self.width(), self.height(), boxes,
                          drag=drag, locked=self.cfg.get('locked', False))
        if pt is None:
            pt = layout.clamp(cfg,layout.screen(x,y),x,y,self.width(),self.height())
        self.move(*pt)
        self._publish()

    def _publish(self):
        layout.publish(self)
        self.save_cfg()

    def _check_layout(self):
        if self._press:
            return
        area = layout.screen(self.x(), self.y())
        w,h = self.card_w(), self.card_h()
        if (self.width(),self.height()) != (w,h) or not area.contains(self.geometry()):
            self._place()

    def snap_back(self):
        self._place(drag=True)

    def _user_close(self):
        self.cfg['closed_at'] = time.time_ns()
        self.save_cfg()
        self.close()

    # -------------------------------------------------- Windows 窗口样式
    def _apply_exstyle(self):
        try:
            u = ctypes.windll.user32
            hwnd = int(self.winId())
            st = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            st = (st | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, st)
        except Exception:
            pass

    def _install_no_minimize(self):
        """吞掉「显示桌面」发来的最小化命令，小部件不会跟着一起消失。"""
        try:
            u = ctypes.windll.user32
            u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
            u.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                            ctypes.c_ssize_t]
            u.CallWindowProcW.restype = ctypes.c_ssize_t
            u.CallWindowProcW.argtypes = [ctypes.c_ssize_t, ctypes.c_void_p,
                                          ctypes.c_uint, ctypes.c_size_t,
                                          ctypes.c_ssize_t]
            hwnd = ctypes.c_void_p(int(self.winId()))
            self._old_proc = u.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)
            if not self._old_proc:
                return
            cb = WNDPROC_CB(self._wnd_proc)
            self._wnd_cb = cb
            u.SetWindowLongPtrW(hwnd, GWLP_WNDPROC,
                                ctypes.cast(cb, ctypes.c_void_p).value)
        except Exception:
            pass

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_SYSCOMMAND and (wparam & 0xFFF0) == SC_MINIMIZE:
                return 0
        except Exception:
            pass
        try:
            return ctypes.windll.user32.CallWindowProcW(
                self._old_proc, ctypes.c_void_p(hwnd), msg, wparam, lparam)
        except Exception:
            return 0

    def _unhook(self):
        try:
            if getattr(self, '_old_proc', 0) and getattr(self, '_wnd_cb', None):
                ctypes.windll.user32.SetWindowLongPtrW(
                    ctypes.c_void_p(int(self.winId())), GWLP_WNDPROC,
                    self._old_proc)
                self._wnd_cb = None
        except Exception:
            pass

    def _to_bottom(self):
        if self._top:
            return
        try:
            HWND_BOTTOM = 1
            ctypes.windll.user32.SetWindowPos(
                int(self.winId()), HWND_BOTTOM, 0, 0, 0, 0,
                0x1 | 0x2 | 0x10)
        except Exception:
            pass

    def showEvent(self, e):
        super().showEvent(e)
        self._to_bottom()

    # -------------------------------------------------- 层级守护
    def _card_titles(self):
        """桌面卡片的窗口标题：各文件夹名 + 「备忘录」。10 秒刷新，改名能跟上。"""
        now = time.monotonic()
        if now < self._titles_at:
            return self._titles
        titles = {'备忘录'}
        for f in desk_cfg().get('folders', []) or []:
            n = str(f.get('name') or '').strip()
            if n:
                titles.add(n)
        self._titles, self._titles_at = titles, now + 10
        return titles

    def _keep_above_cards(self):
        """发现被桌面卡片压住，就把压住者插到自己正下方。

        卡片被鼠标按住的瞬间会被系统激活、蹿到最前（备忘录没有"不抢焦点"
        属性）。这时把压住自己的那几张窗口逐一用 SetWindowPos 插到音乐卡片
        下面——只动 z 序，不动位置也不改激活状态，拖动中的卡片不会被拽走；
        它们原本在哪一层就回到哪一层，不会盖住浏览器。
        （实测语义：SetWindowPos(w, ref) 是把 w 插到 ref 之上，ref 反而垫底。）
        """
        if self._top or not self.isVisible():
            return
        me = int(self.winId())
        try:
            entries = _enum_titled_windows(self._card_titles(), me)
        except Exception:
            return
        mine = next((e for e in entries if e[1] == me), None)
        if mine is None:
            return
        cards = [e for e in entries if e[1] != me]
        cover = [e for e in cards if e[0] < mine[0] and _hit(e[2], mine[2])]
        if not cover:
            return
        for e in cover:
            _U32.SetWindowPos(e[1], me, 0, 0, 0, 0,
                              SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        _zg_log('fix: sank %d card(s) below me (mine z=%s)'
                % (len(cover), mine[0]))

    # -------------------------------------------------- 数据回调
    def on_data(self, d):
        if d.get('binding') != self.worker.binding:
            return
        if not d.get('ok'):
            if self.state.get('ok'):
                self._remember_track()
                self._last_key = None
                self._pos_base = 0.0
                self.state = {'ok': False, 'title': '', 'artist': '',
                              'pos': 0.0, 'dur': 0.0, 'status': 0}
                self.cover = None
                self.update()
            return
        cover = d.pop('cover', None)
        key = (d.get('title') or '', d.get('artist') or '')
        if self._last_key is not None and key != self._last_key:
            self._remember_track()          # 换歌前把上一首的进度记下来
        changed = key != self._last_key or self.state.get('status') != d.get('status')
        self._last_key = key
        if d.get('status') == 4 or (changed and not self._launching):
            self._status = ''
        if cover is not None:              # b'' = 本曲没有封面
            self.cover = None
            if cover:
                pm = QPixmap()
                if pm.loadFromData(cover):
                    self.cover = pm
        self.state = d
        self._pos_base = float(d.get('pos', 0.0))
        self._pos_at = time.monotonic()
        # 每 8 秒左右把进度落一次盘，这样即使程序被强杀也不丢"上次听到哪"
        self._save_tick = getattr(self, '_save_tick', 0) + 1
        if self._save_tick % 20 == 0 or changed:
            self._remember_track()
        self.update()

    def cur_pos(self):
        """进度：轮询值 + 本地流逝时间（播放中才往前跑）。"""
        pos = self._pos_base
        if _ival(self.state.get('status', 0)) == 4:
            pos += time.monotonic() - self._pos_at
        dur = float(self.state.get('dur', 0.0) or 0.0)
        if dur > 0:
            pos = min(pos, dur)
        return max(0.0, pos)

    def playing(self):
        return _ival(self.state.get('status', 0)) == 4

    # -------------------------------------------------- 叫醒播放器
    def _remember_track(self):
        """把当前这首（歌名 + 进度）记进配置，下次拉起播放器时接着放。"""
        t = self.state.get('title') or ''
        if not t or t.startswith('<'):      # '<未知标题>' 这类占位名不记
            return
        path = self.worker.binding[0]
        if not path or self._launching:
            return
        last = self.history()
        if not self.playing() and (not self.same_track(last) or self.cur_pos()<1):
            return
        self.cfg.setdefault('tracks',{})[path] = dict(title=t,
            artist=self.state.get('artist',''), pos=round(self.cur_pos(),1))
        self.save_cfg()

    def history(self):
        return self.cfg.get('tracks',{}).get(self.worker.binding[0],{})

    def same_track(self,last):
        return bool(last.get('title') and last['title']==self.state.get('title')
                    and last.get('artist','')==self.state.get('artist',''))

    def player_name(self):
        path = self.worker.binding[0]
        return PLAYERS.get(stem(path),(os.path.splitext(os.path.basename(path))[0],))[0]

    def _set_players(self,players):
        self.players.update(players)

    def bind_player(self,path,source=''):
        self._remember_track()
        if self._poll:
            self._poll.stop()
        self._launching = False
        self._player_pid = None
        self._status = ''
        self.cfg.update(player_path=path,session_id=source)
        self.worker.binding = (path,source)
        self.state = {'ok':False}
        self._pos_base = 0
        self._last_key = self.cover = None
        if self.worker._loop:
            self.worker._loop.call_soon_threadsafe(setattr,self.worker,'_last_props',None)
        self.save_cfg()
        self.update()

    def browse_player(self):
        path,_ = QFileDialog.getOpenFileName(self,'选择音乐播放器','','应用程序 (*.exe)')
        if path:
            self.bind_player(os.path.normpath(path))

    def resume(self):
        if self._launching or self.playing():
            return
        path = self.worker.binding[0]
        if not path:
            self._status = '请先右键选择播放器'
            self.update()
            return
        self._launching = True
        self._status = '正在连接播放器…'
        self._resume_track = dict(self.history())
        self._player_pid = None
        self._sent_play = False
        self._wait_left = 60
        if self._poll is None:
            self._poll = QTimer(self)
            self._poll.setInterval(250)
            self._poll.timeout.connect(self._poll_player)
        self._poll.start()
        self._poll_player()
        self.update()

    def _finish_resume(self,status=''):
        self._poll.stop()
        self._launching = False
        self._status = status
        self.update()

    def _poll_player(self):
        if not self._launching:
            return
        self._wait_left -= 1
        if self._wait_left <= 0:
            self._finish_resume('请在播放器中播放一次，检查系统媒体控制')
            return
        if not self.state.get('ok'):
            # Let a newly selected live session publish before starting another process.
            if any(matches(self.worker.binding[0],src,self.worker.binding[1]) for src in self.worker.sources):
                return
            if self._wait_left<=57 and not self._player_pid:
                exe = self.worker.binding[0]
                if not os.path.isfile(exe) or not exe.lower().endswith('.exe'):
                    self._finish_resume('找不到播放器，请右键重新选择')
                    return
                try:
                    self._proc = subprocess.Popen([exe],cwd=os.path.dirname(exe),
                                                  creationflags=0x00000008|0x00000200)
                    self._player_pid = self._proc.pid
                except OSError:
                    self._finish_resume('播放器启动失败，请右键重新选择')
            return
        if not self.playing():
            if not self._sent_play or self._wait_left in (42,20):
                self.worker.cmd('play')
                self._sent_play = True
            return
        last = self._resume_track
        if not self.state.get('title') and self._wait_left>4:
            return
        pos = float(last.get('pos',0))
        dur = float(self.state.get('dur',0))
        if self.same_track(last) and pos>2 and (dur<=0 or pos<dur-3) and self.cur_pos()<2:
            self.worker.seek(pos)
        if self._player_pid:
            self._minimize_player()
        self._finish_resume()
        if not self.same_track(last) or self.cur_pos()>=2:
            self._remember_track()

    def _minimize_player(self):
        """把播放器主窗口最小化（用户要的是后台播放，不是弹个窗口出来）。"""
        try:
            u = ctypes.windll.user32
            hits = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_ssize_t)
            def cb(hwnd, _l):
                pid = ctypes.c_ulong()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if not u.IsWindowVisible(hwnd):
                    return True
                if pid.value == self._player_pid:
                    if u.IsIconic(hwnd) == 0:
                        hits.append(hwnd)
                return True

            u.EnumWindows(cb, 0)
            for hwnd in hits:
                u.ShowWindow(hwnd, 6)       # SW_MINIMIZE
        except Exception:
            pass

    # -------------------------------------------------- 布局与命中区
    def _geo(self):
        """(封面矩形, 标题矩形, 歌手矩形, 按钮矩形表, 进度条矩形)"""
        s = self.s
        w, h = self.card_w(), self.card_h()
        cv = QRect(s(PAD), (h - s(COVER)) // 2, s(COVER), s(COVER))
        tx = cv.right() + s(14)
        tw = w - s(PAD) - tx
        title = QRect(tx, s(16), tw, s(22))
        artist = QRect(tx, s(40), tw, s(18))
        by = s(62)
        bw = s(28)
        gap = s(6)
        btns = {
            'prev': QRect(tx, by, bw, bw),
            'play': QRect(tx + bw + gap, by, bw, bw),
            'next': QRect(tx + 2 * (bw + gap), by, bw, bw),
        }
        bar = QRect(tx, h - s(20), tw, s(3))
        return cv, title, artist, btns, bar

    def _seek_zone(self):
        """进度条的可点击范围（放大一点好点）。"""
        cv, _t, _a, _b, bar = self._geo()
        return QRect(bar.left() - self.s(4), bar.top() - self.s(8),
                     bar.width() + self.s(8), self.s(20))

    def _btn_at(self, pos):
        cv, _t, _a, btns, _bar = self._geo()
        for k, r in btns.items():
            if r.contains(pos):
                return k
        return None

    # -------------------------------------------------- 绘制
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w, h, r = self.card_w(), self.card_h(), self.radius()
        card = QRectF(0, 0, w, h)

        # 卡片底：和桌面文件夹同一档半透明白，透出真实壁纸
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 70))
        p.drawRoundedRect(card, r, r)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 150), 1))
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), r, r)

        cv, t_r, a_r, btns, bar = self._geo()

        # 封面（圆角裁切）
        path = QPainterPath()
        path.addRoundedRect(QRectF(cv), self.s(12), self.s(12))
        p.save()
        p.setClipPath(path)
        if self.cover is not None and not self.cover.isNull():
            scaled = self.cover.scaled(cv.size(),
                                       Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                       Qt.TransformationMode.SmoothTransformation)
            sx = cv.x() - (scaled.width() - cv.width()) // 2
            sy = cv.y() - (scaled.height() - cv.height()) // 2
            p.drawPixmap(int(sx), int(sy), scaled)
        else:
            p.fillRect(QRectF(cv), QColor(255, 255, 255, 90))
            p.setPen(QColor(150, 143, 132))
            f = QFont('Segoe UI Symbol', int(self.s(30) / max(self.scale, 0.5)))
            p.setFont(f)
            p.drawText(QRectF(cv), Qt.AlignmentFlag.AlignCenter, '♪')
        p.restore()

        ok = bool(self.state.get('ok'))
        if ok:
            title = self.state.get('title') or ''
            artist = self._status or self.state.get('artist') or ''
        else:
            title = self._status or self.history().get('title') or self.player_name() or '连接音乐播放器'
            artist = (self.player_name()+' · 点击继续播放' if self.worker.binding[0]
                      else '右键选择音乐软件')

        # 标题
        f = QFont('Microsoft YaHei', 0)
        f.setPixelSize(max(10, self.s(14)))
        f.setBold(True)
        p.setFont(f)
        p.setPen(COLOR_TEXT if ok else COLOR_SUB)
        fm = QFontMetrics(f)
        p.drawText(t_r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm.elidedText(title, Qt.TextElideMode.ElideRight, t_r.width()))

        # 歌手
        f2 = QFont('Microsoft YaHei', 0)
        f2.setPixelSize(max(9, self.s(11)))
        p.setFont(f2)
        p.setPen(COLOR_SUB)
        fm2 = QFontMetrics(f2)
        p.drawText(a_r, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm2.elidedText(artist, Qt.TextElideMode.ElideRight, a_r.width()))

        # 三个按钮
        for k, rect in btns.items():
            self._paint_button(p, k, rect)

        # 时间文字（右对齐，和按钮同一行）
        pos, dur = self.cur_pos(), float(self.state.get('dur', 0.0) or 0.0)
        f3 = QFont('Consolas', 0)
        f3.setPixelSize(max(9, self.s(11)))
        p.setFont(f3)
        p.setPen(COLOR_SUB)
        tline = band = ''
        if ok and dur > 0:
            tline, band = self._mmss(pos), self._mmss(dur)
        right = QRect(btns['next'].right() + self.s(8), btns['next'].top(),
                      self.card_w() - self.s(PAD) - btns['next'].right()
                      - self.s(8), btns['next'].height())
        p.drawText(right, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   f'{tline} / {band}' if band else '')

        # 进度条
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(60, 54, 46, 40))
        p.drawRoundedRect(QRectF(bar), self.s(1.5), self.s(1.5))
        if ok and dur > 0:
            frac = max(0.0, min(1.0, pos / dur))
            pw = bar.width() * frac
            if pw > 0:
                p.setBrush(COLOR_ACCENT)
                p.drawRoundedRect(QRectF(bar.left(), bar.top(), pw, bar.height()),
                                  self.s(1.5), self.s(1.5))
                if 0.02 < frac < 0.98:
                    kr = self.s(3.5)
                    p.setBrush(QColor(255, 255, 255, 230))
                    p.drawEllipse(QRectF(bar.left() + pw - kr, bar.center().y() - kr,
                                         kr * 2, kr * 2))
        p.end()

    def _paint_button(self, p, key, rect):
        hovered = (self._hover == key)
        if hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 150))
            p.drawRoundedRect(QRectF(rect).adjusted(-2, -2, 2, 2),
                              self.s(9), self.s(9))
        c = QColor(38, 34, 28) if self.state.get('ok') else QColor(150, 143, 132)
        cx, cy = rect.center().x(), rect.center().y()
        u = rect.width() / 28.0            # 统一按 28px 设计稿缩放
        if key == 'play':
            if self.playing():
                bw, bh = 3.2 * u, 11 * u
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                p.drawRoundedRect(QRectF(cx - bw * 1.6, cy - bh / 2, bw, bh),
                                  1.2 * u, 1.2 * u)
                p.drawRoundedRect(QRectF(cx + bw * 0.6, cy - bh / 2, bw, bh),
                                  1.2 * u, 1.2 * u)
            else:
                path = QPainterPath()
                path.moveTo(cx - 4 * u, cy - 5.5 * u)
                path.lineTo(cx + 5 * u, cy)
                path.lineTo(cx - 4 * u, cy + 5.5 * u)
                path.closeSubpath()
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(c)
                p.drawPath(path)
        else:
            # 上一首 = |◀（竖杠在左、尖朝左），下一首 = ▶|（尖朝右、竖杠在右）。
            # 竖杠画在三角"后面"（尖朝向的那一侧），和暂停的两根杠区分开。
            sgn = -1 if key == 'prev' else 1
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(c)
            bar_w = 1.2 * u
            bar_x = cx + sgn * 6.1 * u - (bar_w if sgn > 0 else 0)
            p.drawRoundedRect(QRectF(bar_x, cy - 5.5 * u, bar_w, 11 * u),
                              0.5 * u, 0.5 * u)
            apex = cx + sgn * 3.9 * u          # 尖端：朝拖动方向
            base = cx - sgn * 6.1 * u          # 底边
            path = QPainterPath()
            path.moveTo(base, cy - 5.5 * u)
            path.lineTo(apex, cy)
            path.lineTo(base, cy + 5.5 * u)
            path.closeSubpath()
            p.drawPath(path)

    @staticmethod
    def _mmss(sec):
        sec = max(0, int(sec))
        return f'{sec // 60}:{sec % 60:02d}'

    # -------------------------------------------------- 交互
    def mouseMoveEvent(self, e):
        if self._press is not None:
            delta = e.globalPosition().toPoint() - self._press['gp']
            # 手抖 6px 以内不算拖动（否则想点一下就发现卡片歪了）
            if not self._press['moved'] and delta.manhattanLength() < 6:
                return
            self._press['moved'] = True
            if self.is_locked():
                return
            self.setWindowOpacity(0.86)      # 和文件夹卡片/备忘录拖动时同一档
            self.move(self._press['origin'] + delta)
            return
        h = self._btn_at(e.position().toPoint())
        if h != self._hover:
            self._hover = h
            self.update()

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position().toPoint()
        if self._btn_at(pos) or self._seek_zone().contains(pos):
            return
        self._press = {'gp': e.globalPosition().toPoint(),
                       'origin': self.pos(), 'moved': False}

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.setWindowOpacity(1.0)
        pr, self._press = self._press, None
        pos = e.position().toPoint()
        if pr and pr['moved']:
            if not self.is_locked():
                self.snap_back()            # 松手吸到网格，不留半格位置
            return
        self._to_bottom()                   # 点一下也回桌面层（和备忘录一致）
        hit = self._btn_at(pos)
        if hit == 'play':
            if self.playing():
                if self._launching:
                    self._finish_resume()
                self.worker.cmd('toggle')
            else:
                self.resume()
            return
        if hit in ('prev', 'next'):
            self.worker.cmd(hit)
            return
        zone = self._seek_zone()
        if not self.rect().contains(pos):
            return
        if zone.contains(pos) and self.state.get('dur'):
            dur = float(self.state.get('dur', 0.0) or 0.0)
            _cv, _t, _a, _b, bar = self._geo()
            if dur > 0 and bar.width() > 0:
                frac = (pos.x() - bar.left()) / bar.width()
                frac = max(0.0, min(1.0, frac))
                self.worker.seek(dur * frac)
                self._pos_base = dur * frac
                self._pos_at = time.monotonic()
                self.update()

        elif pr or zone.contains(pos):
            self.resume()

    def leaveEvent(self, e):
        self._hover = None
        self.update()

    def contextMenuEvent(self, e):
        m = QMenu(self)
        players = m.addMenu('连接音乐软件')
        selected,exact = self.worker.binding
        choices = dict(self.players)
        if selected:
            choices[stem(selected)] = selected
        for key,path in choices.items():
            label = PLAYERS.get(key,(os.path.basename(path),))[0]
            action = players.addAction(label)
            action.setCheckable(True)
            action.setChecked(selected==path)
            action.triggered.connect(lambda checked,p=path: self.bind_player(p))
        players.addSeparator()
        players.addAction('选择其他播放器…',self.browse_player)
        if selected:
            if self.worker.sources or exact:
                sessions = players.addMenu('指定媒体会话')
                for source in ('',*sorted(set(self.worker.sources+(exact,))-{''})):
                    action = sessions.addAction(source or '按播放器自动匹配')
                    action.setCheckable(True)
                    action.setChecked(source==exact)
                    action.triggered.connect(lambda checked,s=source: self.bind_player(selected,s))
            players.addAction('取消连接',lambda: self.bind_player(''))
        sub = m.addMenu('尺寸')
        for label, sc in (('小', 0.86), ('中', 1.0), ('大', 1.18)):
            a = sub.addAction(label)
            a.setCheckable(True)
            a.setChecked(abs(self.scale - sc) < 0.01)
            a.triggered.connect(lambda _c, v=sc: self.set_scale(v))
        m.addSeparator()
        top = m.addAction('总在最前')
        top.setCheckable(True)
        top.setChecked(self._top)
        top.triggered.connect(lambda on: self.set_on_top(on))
        lk = m.addAction('固定位置（防误拖）')
        lk.setCheckable(True)
        lk.setChecked(self.is_locked())
        lk.triggered.connect(lambda _c: self.toggle_lock())
        m.addSeparator()
        m.addAction('关闭小部件', self._user_close)
        m.exec(e.globalPos())
        m.deleteLater()

    def toggle_lock(self):
        self.cfg['locked'] = not self.is_locked()
        self.save_cfg()

    def is_locked(self):
        return bool(self.cfg.get('locked', False))

    def set_scale(self, sc):
        self.scale = float(sc)
        self.cfg['scale'] = self.scale
        self._place()
        self.update()

    def set_on_top(self, on):
        self._top = bool(on)
        self.cfg['on_top'] = self._top
        self.save_cfg()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._top)
        self.show()
        self._publish()
        if not self._top:
            self._to_bottom()

    def closeEvent(self, e):
        self._remember_track()
        try:
            with open(os.path.join(LOG_DIR, 'musicwidget-crash.log'),
                      'a', encoding='utf-8') as f:
                import datetime
                f.write(f'{datetime.datetime.now():%H:%M:%S} closeEvent pid='
                        f'{os.getpid()}\n')
        except Exception:
            pass
        self._unhook()
        super().closeEvent(e)


def main():
    # 无控制台运行（pythonw）时把崩溃记录到文件，否则死得悄无声息没法排查
    import faulthandler, traceback
    log_path = os.path.join(LOG_DIR, 'musicwidget-crash.log')
    log = open(log_path, 'a', buffering=1, encoding='utf-8')
    faulthandler.enable(log)
    sys.stderr = log

    def _hook(t, v, tb):
        traceback.print_exception(t, v, tb, file=log)
    sys.excepthook = _hook

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(True)
    w = MusicWidget()

    # 心跳：每 10 秒写一次时间戳，用来精确判断进程何时死、被谁杀
    import datetime
    hb = os.path.join(LOG_DIR, 'musicwidget-heartbeat.txt')

    def beat():
        try:
            with open(hb, 'w', encoding='utf-8') as f:
                f.write(f'{datetime.datetime.now():%H:%M:%S} pid={os.getpid()}\n')
        except Exception:
            pass
    beat()
    t = QTimer()
    t.setInterval(10000)
    t.timeout.connect(beat)
    t.start()

    sys.exit(app.exec())


if __name__ == '__main__':
    main()
