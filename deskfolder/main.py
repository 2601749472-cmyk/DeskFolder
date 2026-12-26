# -*- coding: utf-8 -*-
"""PC桌面安卓风格文件夹 —— 把 Windows 桌面变成手机式文件夹。

入口文件。运行：pythonw main.py（或双击 启动.bat）
"""
import os
import sys
import time
import subprocess
import winreg

_MUTEX = None


def _already_running():
    """已经有一个实例在跑就返回 True。

    必须在导入 Qt / util / 建窗口之前做：晚一步的话第二个实例会把整个 Qt
    都加载完再退出，白白占内存，以前还会卡在"已经在运行"的对话框上，
    变成一个退不掉的僵尸进程。
    """
    global _MUTEX
    import ctypes
    k = ctypes.windll.kernel32
    k.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k.CreateMutexW.restype = ctypes.c_void_p
    _MUTEX = k.CreateMutexW(None, 0, 'DeskFolder-SingleInstance-v1')
    return ctypes.GetLastError() == 183      # ERROR_ALREADY_EXISTS


if _already_running():
    sys.exit(0)          # 静默退出：先跑的那个托盘图标还在，没必要打招呼

from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QIcon, QFont
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu, QInputDialog, QMessageBox

import util
import desklayout as layout
from folderwin import FolderWindow, to_qpixmap

# 音乐小部件是独立的小程序（同级的 musicwidget 目录，另一个后台进程），
# 这里只负责"拉起 / 关掉"，不掺和它自己的逻辑。
#
# 目录取"程序所在位置 + musicwidget"：
#   · 源码运行时程序在 deskfolder/，同级就是 ../musicwidget —— 对得上；
#   · 打包成 exe 后 __file__ 在临时解包目录里，不能用，要改用 exe 自己的目录，
#     发布包结构就是「主程序.exe + musicwidget/」平铺在一起。
def _base_dir():
    if getattr(sys, 'frozen', False):       # PyInstaller 打包后
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _side_dir(name):
    """小部件目录在哪：

    · 发布版：exe 同级就平铺着 musicwidget/；
    · 源码版：main.py 在 deskfolder/ 里，小部件是它的**兄弟目录**（上一级）。
    两种都试，谁存在用谁。以前只找同级，源码版开机自启会静默失败——
    平时小部件已经手动开着，_launch_side 看见窗口就直接返回，这个坑一直没露出来。
    """
    base = _base_dir()
    same = os.path.normpath(os.path.join(base, name))
    if getattr(sys, 'frozen', False) or os.path.isdir(same):
        return same
    up = os.path.normpath(os.path.join(base, '..', name))
    if os.path.isdir(up):
        return up
    return same


MUSIC_DIR = _side_dir('musicwidget')
MUSIC_TITLE = '音乐'          # 小部件窗口标题（widget.py 的 setWindowTitle）


def system_shutting_down():
    """系统正在关机/注销？这时"窗口不见了"是被系统杀掉的，不是用户关的。"""
    try:
        import ctypes
        return bool(ctypes.windll.user32.GetSystemMetrics(0x2000))  # SM_SHUTTINGDOWN
    except Exception:
        return False


def shell_folder(name):
    try:
        k = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders')
        v, _ = winreg.QueryValueEx(k, name)
        winreg.CloseKey(k)
        return os.path.expandvars(v)
    except Exception:
        return os.path.join(os.path.expanduser('~'), name)


def make_tray_icon():
    from PIL import Image, ImageDraw      # 卡片已经显示出来了，这时再导入不影响观感
    im = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((5, 5, 59, 59), radius=15,
                        fill=(64, 116, 186, 238),
                        outline=(255, 255, 255, 225), width=2)
    for i in range(2):
        for j in range(2):
            d.rounded_rectangle((16 + i * 17, 16 + j * 17,
                                 29 + i * 17, 29 + j * 17),
                                radius=4, fill=(255, 255, 255, 232))
    return QIcon(to_qpixmap(im))


class DeskFolder:
    def __init__(self, qapp):
        self.qapp = qapp
        self.cfg = util.load_config()
        if layout.fix_spacing(self.cfg):
            util.save_config(self.cfg)
        self.wins = []
        self.wallpaper_version = 0
        self._wp_mtime = self.wallpaper_mtime()

        if not self.cfg['folders']:
            self.cfg['folders'].append({'name': '我的文件夹', 'col': 1, 'row': 0})
            util.save_config(self.cfg)

        if layout.migrate_tiles(self.cfg, self.music_boxes()):
            self.save()

        # 开机时磁盘正忙，顺序很讲究：**先让卡片出现在屏幕上，再做别的**。
        # 每建一个就立刻 show + 强制刷新，第一张卡片因此几乎是马上就能看到。
        for f in self.cfg['folders']:
            w = FolderWindow(self, f)
            w.show()
            self.wins.append(w)
            self.qapp.processEvents()
        self.qapp.processEvents()

        self.memo = None                 # 备忘录卡片（按需创建）
        self.set_memo_visible(self.cfg['memo'].get('visible', True),
                              save=False, quiet=True)

        # 音乐小部件：配置里没有这一项时，按"现在是否正在跑"补一个初值，
        # 免得老配置升级上来被当成没勾选，把用户正在用的窗口判成"不该存在"。
        self._music_wait = 0.0
        self._session_start = time.time_ns()
        if 'music_widget' not in self.cfg:
            self.cfg['music_widget'] = bool(self.music_hwnd())
            self.save()

        self.build_tray()

        if self.cfg.get('music_widget'):
            # 让文件夹卡片先露面，再把音乐小部件叫起来（开机时磁盘正忙）
            QTimer.singleShot(1500, lambda: self.cfg.get('music_widget') and self.launch_music_widget())

        self.music_timer = QTimer()      # 小部件被外部关掉时同步托盘勾选
        self.music_timer.timeout.connect(self.sync_music_state)
        self.music_timer.start(3000)

        self.timer = QTimer()        # 壁纸变化检查
        self.timer.timeout.connect(self.check_wallpaper)
        self.timer.start(4000)

        self.bottom_timer = QTimer()  # 让文件夹卡片始终沉在其他窗口之下（拖动中也沉）
        self.bottom_timer.timeout.connect(self.push_folders_to_bottom)
        self.bottom_timer.start(200)

        # 图标加载：卡片显示之后才慢慢填，事件循环一空就加载几个
        self.icon_timer = QTimer()
        self.icon_timer.timeout.connect(self.load_icons_tick)
        self.kick_icons()
        self.qapp.screenAdded.connect(self._screen_added)
        self.qapp.screenRemoved.connect(self.reflow)
        for screen in self.qapp.screens():
            screen.availableGeometryChanged.connect(self.reflow)

    def load_icons_tick(self):
        busy = False
        for w in self.wins:
            if w.load_some_icons(2):
                busy = True
        if not busy:
            self.icon_timer.stop()

    def kick_icons(self):
        """有图标要加载就把加载定时器打开（卡片刚刷新时会被调用）。"""
        t = getattr(self, 'icon_timer', None)
        if t is not None and not t.isActive():
            t.start(0)      # 0 = 事件循环一空闲就跑，不抢别的事

    def push_folders_to_bottom(self):
        if self.qapp.activePopupWidget() is not None or any(w.popup for w in self.wins):
            return
        for w in self.wins:
            w.send_bottom()
        if self.memo is not None and self.memo.isVisible():
            self.memo.send_bottom()

    # ------------------------------------------------------------ 备忘录
    def set_memo_visible(self, on, save=True, quiet=False):
        """显示 / 隐藏备忘录卡片。首次显示时才真正建窗口。"""
        on = bool(on)
        memo = self.cfg.setdefault('memo', {})
        memo['visible'] = on
        if save:
            self.save()
        if on:
            if self.memo is None:
                from memocard import MemoCard
                self.memo = MemoCard(self)
            else:
                self.memo.relayout()
                self.memo.show()
                self.memo.send_bottom()
        elif self.memo is not None:
            self.memo.hide()
        self.balance_rows()
        act = getattr(self, 'memo_action', None)
        if act is not None and act.isChecked() != on:
            act.setChecked(on)

    # ------------------------------------------------------------ 音乐小部件
    def _widget_hwnd(self, title):
        """按"窗口标题 + Qt 类名"找独立小部件的窗口，没在跑返回 0。

        小部件是另一个进程，拿不到它的 QWidget，只好问系统要窗口句柄：
        标题对上、类名是 Qt 开头的才算（避免误伤同名的别的窗口）。
        """
        try:
            import ctypes
            u = ctypes.windll.user32
            found = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_ssize_t)
            def cb(h, _l):
                if not u.IsWindowVisible(h):
                    return True
                buf = ctypes.create_unicode_buffer(64)
                u.GetWindowTextW(h, buf, 64)
                if buf.value == title:
                    cls = ctypes.create_unicode_buffer(64)
                    u.GetClassNameW(h, cls, 64)
                    if cls.value.startswith('Qt'):
                        found.append(h)
                return True

            u.EnumWindows(cb, 0)
            return int(found[0]) if found else 0
        except Exception:
            return 0

    def music_boxes(self):
        rect = util.music_widget_rect(self.cfg)
        return [rect] if rect else []

    def music_hwnd(self):
        return self._widget_hwnd(MUSIC_TITLE)

    def _launch_side(self, wd, title, wait_attr):
        """拉起独立小部件（脱离本进程，关掉本程序它也继续跑）。"""
        if self._widget_hwnd(title):
            return True
        try:
            flags = 0x00000008 | 0x00000200      # DETACHED_PROCESS | NEW_PROCESS_GROUP
            side_exe = bat = None
            if getattr(sys, 'frozen', False):
                side_exe = os.path.join(wd, '音乐小部件.exe')
                if not os.path.isfile(side_exe):
                    return False
            elif os.path.isdir(wd):
                for name in sorted(os.listdir(wd)):
                    low = name.lower()
                    # 发布版：目录里直接躺着打包好的小部件的 exe，优先拉它
                    if low.endswith('.exe') and not low.startswith('python'):
                        side_exe = os.path.join(wd, name)
                        break
                for name in os.listdir(wd):      # 源码版：找「启动 *.bat」
                    if name.startswith('启动') and name.endswith('.bat'):
                        bat = os.path.join(wd, name)
                        break
            if side_exe:
                subprocess.Popen([side_exe], cwd=wd,
                                 creationflags=flags, close_fds=True)
            elif bat:
                subprocess.Popen(['cmd', '/c', bat], cwd=wd,
                                 creationflags=flags, close_fds=True)
            else:
                # 没有 bat 就直接用 pythonw 起脚本（打包后同理，换成 exe 再说）
                script = os.path.join(wd, 'widget.py')
                if not os.path.isfile(script):
                    return False
                exe = sys.executable
                if exe.lower().endswith('python.exe'):
                    exe = exe[:-len('python.exe')] + 'pythonw.exe'
                subprocess.Popen([exe, script], cwd=wd,
                                 creationflags=flags, close_fds=True)
            setattr(self, wait_attr, time.monotonic() + 12)   # 启动宽限期
            return True
        except Exception:
            return False

    def _close_side(self, title):
        """客客气气地关（发 WM_CLOSE，让它自己走 closeEvent 清定时器）。"""
        h = self._widget_hwnd(title)
        if not h:
            return
        try:
            import ctypes
            ctypes.windll.user32.PostMessageW(h, 0x0010, 0, 0)   # WM_CLOSE
        except Exception:
            pass

    def launch_music_widget(self):
        return self._launch_side(MUSIC_DIR, MUSIC_TITLE, '_music_wait')

    def close_music_widget(self):
        self._close_side(MUSIC_TITLE)

    def set_music_visible(self, on):
        """托盘勾选：勾上=立刻启动、并且以后开机跟着本程序一起起；取消=关掉。"""
        on = bool(on)
        self.cfg['music_widget'] = on
        self.cfg['music_widget_changed'] = time.time_ns()
        self.save()
        self._music_wait = time.monotonic() + 5      # 命令刚下达，别让同步逻辑抢着改
        if on:
            ok = self.launch_music_widget()
            if not ok:
                self.tray.showMessage(util.APP_NAME, '没找到 musicwidget 目录，启动失败',
                                      QSystemTrayIcon.MessageIcon.Warning, 3000)
        else:
            self.close_music_widget()
        self._set_music_action(on)

    def _set_music_action(self, on):
        """同步勾选状态但不触发信号（否则会和 set_music_visible 互相叫）。"""
        act = getattr(self, 'music_action', None)
        if act is None or act.isChecked() == on:
            return
        act.blockSignals(True)
        act.setChecked(on)
        act.blockSignals(False)

    def _sync_side(self, kind, hwnd):
        if time.monotonic() < getattr(self, '_'+kind+'_wait') or system_shutting_down():
            return
        key = kind+'_widget'
        data = layout.widget_data(util.APP_DIR, kind)
        closed = data.get('closed_at', 0)
        if hwnd():
            on = True
        elif closed > max(self._session_start, self.cfg.get(key+'_changed', 0)):
            on = False
        else:
            return  # A crash or slow launch must not change startup preferences.
        if bool(self.cfg.get(key)) != on:
            self.cfg[key] = on
            self.cfg[key+'_changed'] = time.time_ns()
            self.save()
            self._set_action_checked(kind+'_action', on)

    def sync_music_state(self):
        self._sync_side('music', self.music_hwnd)

    def _set_action_checked(self, attr, on):
        """同步某个托盘勾选状态但不触发信号（否则会和 set_visible 互相叫）。"""
        act = getattr(self, attr, None)
        if act is None or act.isChecked() == on:
            return
        act.blockSignals(True)
        act.setChecked(on)
        act.blockSignals(False)

    # ------------------------------------------------------------ 环境
    def screen_rect(self):
        return self.qapp.primaryScreen().availableGeometry()

    def dpr(self):
        return self.qapp.primaryScreen().devicePixelRatio() or 1.0

    def desktop_dir(self):
        return shell_folder('Desktop')

    def wallpaper_mtime(self):
        p = util.wallpaper_path()
        try:
            return os.path.getmtime(p) if p and os.path.isfile(p) else 0
        except Exception:
            return 0

    def check_wallpaper(self):
        m = self.wallpaper_mtime()
        if m != self._wp_mtime:
            self._wp_mtime = m
            self.wallpaper_version += 1
            for w in self.wins:
                w._bg_key = None
                w.update()

    # ------------------------------------------------------------ 管理
    def save(self):
        util.save_config(self.cfg)

    def balance_rows(self):
        """Redistribute only full rows on one display, leaving locked cards in place."""
        cards = list(self.wins)
        if self.memo and self.memo.isVisible():
            cards.append(self.memo)
        if len(cards) < 3:
            return
        groups = {}
        for w in cards:
            area = layout.screen(w.x(), w.y())
            groups.setdefault((area.getRect(), w.y()), []).append(w)
        changed = False
        for row in groups.values():
            if len(row) < 3:
                continue
            row.sort(key=lambda w: w.x())
            area = layout.screen(row[0].x(), row[0].y())
            xs = layout.balanced_row(self.cfg, area, [w.geometry().getRect() for w in row])
            if not xs:
                continue
            moves = [(w, x) for w, x in zip(row, xs) if x != w.x()]
            if not moves:
                continue
            others = [w.geometry().getRect() for w in cards if w not in row]
            others.extend(self.music_boxes())
            if any((w.state if w is self.memo else w.folder).get('locked')
                   or not layout.clear(x, w.y(), w.width(), w.height(), others)
                   for w, x in moves):
                continue
            for w, x in moves:
                if w is self.memo:
                    w.state['x'] = x
                else:
                    layout.store_position(self.cfg, w.folder, x, w.y())
                w.move(x, w.y())
                changed = True
        # Match each stack to the measured spacing on its own display.
        spacing = {}
        above = {}
        for (display, top), row in sorted(groups.items()):
            row.sort(key=lambda w: w.x())
            boxes = [w.geometry().getRect() for w in row]
            gap = layout.row_spacing(boxes)
            if gap is not None and gap <= layout.ROW_SLACK:
                spacing.setdefault(display, gap)
            prior = above.setdefault(display, [])
            if display in spacing and prior:
                area = layout.screen(row[0].x(), top)
                y = layout.aligned_top(self.cfg, boxes, prior, spacing[display], area)
                if y is not None and y != top:
                    others = [w.geometry().getRect() for w in cards if w not in row]
                    others.extend(self.music_boxes())
                    if all(not (w.state if w is self.memo else w.folder).get('locked')
                           and layout.clear(w.x(), y, w.width(), w.height(), others)
                           for w in row):
                        for w in row:
                            if w is self.memo:
                                w.state['y'] = y
                            else:
                                layout.store_position(self.cfg, w.folder, w.x(), y)
                            w.move(w.x(), y)
                        changed = True
            prior.extend(w.geometry().getRect() for w in row)
        if changed:
            self.save()

    def add_folder(self, name, cols=None, rows=None):
        try:
            util.check_name(name, self.cfg)
        except ValueError as exc:
            QMessageBox.warning(None, '无法新建', str(exc))
            return
        f = {'name': name}
        if cols:
            f['cols'], f['rows'] = cols, rows
        boxes = [w.geometry().getRect() for w in self.wins]
        if self.memo and self.memo.isVisible():
            boxes.append(self.memo.geometry().getRect())
        boxes.extend(self.music_boxes())
        for screen in self.qapp.screens():
            area = screen.availableGeometry()
            w, h = layout.metrics(self.cfg, f, area)[3:]
            point = layout.place(self.cfg, area, area.x(), area.y(), w, h, boxes)
            if point:
                layout.store_position(self.cfg, f, *point)
                break
        else:
            QMessageBox.information(None, '空间不足', '请先缩小或移动已有卡片，再新建文件夹。')
            return
        try:
            os.mkdir(util.folder_path(name))
        except OSError as exc:
            QMessageBox.warning(None, '无法创建目录', str(exc))
            return
        self.cfg['folders'].append(f)
        self.save()
        w = FolderWindow(self, f)
        w.show()
        self.wins.append(w)
        w.avoid_overlap()        # 位置被占了就自动让开
        self.balance_rows()
        return w

    def remove_folder(self, win):
        try:
            self.cfg['folders'].remove(win.folder)
        except ValueError:
            pass
        try:
            self.wins.remove(win)
        except ValueError:
            pass
        self.save()
        win.close()
        if self.memo:
            self.memo.relayout()
        self.balance_rows()

    def refresh_all(self):
        self.wallpaper_version += 1
        for w in self.wins:
            w.refresh()

    def _screen_added(self, screen):
        screen.availableGeometryChanged.connect(self.reflow)
        self.reflow()

    def reflow(self, *_):
        for w in self.wins:
            w.relayout()
        for w in self.wins:
            w.avoid_overlap()
        if self.memo:
            self.memo.relayout()
        self.balance_rows()

    def _add_sysicon_menu(self, menu):
        """桌面系统图标（此电脑/回收站等）的显示开关，等价于系统的"桌面图标设置"。"""
        sm = menu.addMenu('桌面系统图标')
        self._sys_actions = []
        for name in util.SYS_ICONS:
            shown = util.sysicon_shown(name)
            a = sm.addAction(name)
            a.setCheckable(True)
            a.setChecked(bool(shown))
            a.setEnabled(shown is not None)
            a.triggered.connect(
                lambda _c, n=name, act=a: self.toggle_sysicon(n, act.isChecked()))
            self._sys_actions.append((name, a))
        sm.addSeparator()
        sm.addAction('全部显示', lambda: self.all_sysicons(True))
        sm.addAction('全部隐藏', lambda: self.all_sysicons(False))

    def toggle_sysicon(self, name, show):
        util.set_sysicon(name, show)

    def all_sysicons(self, show):
        for name in util.SYS_ICONS:
            util.set_sysicon(name, show)
        for name, a in self._sys_actions:
            a.setChecked(show)

    def toggle_autostart(self, on):
        ok = util.set_autostart(on)
        self.auto_action.setChecked(util.autostart_enabled())
        self.tray.showMessage(
            util.APP_NAME,
            ('已设置为开机自动启动' if on else '已取消开机自动启动')
            if ok else '设置失败（注册表写入被拒绝）',
            QSystemTrayIcon.MessageIcon.Information, 2500)

    # ------------------------------------------------------------ 托盘
    def build_tray(self):
        self.tray = QSystemTrayIcon(make_tray_icon(), self.qapp)
        self.tray.setToolTip(util.APP_NAME)

        menu = QMenu()
        menu.setStyleSheet(
            'QMenu{background:#2b2b30;color:#eee;border:1px solid #444;padding:4px;}'
            'QMenu::item{padding:7px 24px;border-radius:4px;}'
            'QMenu::item:selected{background:#3f6fb5;}')
        menu.addAction('新建文件夹…', self.prompt_new)
        self.memo_action = menu.addAction('备忘录卡片')
        self.memo_action.setCheckable(True)
        self.memo_action.setChecked(bool(self.cfg['memo'].get('visible', True)))
        self.memo_action.toggled.connect(self.set_memo_visible)
        self.music_action = menu.addAction('音乐小部件')
        self.music_action.setCheckable(True)
        self.music_action.setChecked(bool(self.cfg.get('music_widget')))
        self.music_action.toggled.connect(self.set_music_visible)
        self._add_sysicon_menu(menu)
        self.auto_action = menu.addAction('开机自动启动')
        self.auto_action.setCheckable(True)
        self.auto_action.setChecked(util.autostart_enabled())
        self.auto_action.triggered.connect(
            lambda _c: self.toggle_autostart(self.auto_action.isChecked()))
        menu.addAction('刷新（重取壁纸）', self.refresh_all)
        menu.addSeparator()
        menu.addAction('打开数据目录', lambda: os.startfile(util.APP_DIR))
        menu.addSeparator()
        menu.addAction('退出', self.quit)

        self.tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.on_tray_activated)
        self.tray.show()

    def on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.prompt_new()

    def prompt_new(self):
        name, ok = QInputDialog.getText(None, '新建文件夹', '名称：', text='新文件夹')
        if ok and name.strip():
            self.add_folder(name.strip())

    def quit(self):
        self.save()
        self.qapp.quit()


def main():
    # pythonw 没有控制台，异常/崩溃都看不见；全部落到日志文件
    log_path = os.path.join(util.APP_DIR, 'crash.log')
    log = open(log_path, 'a', encoding='utf-8', buffering=1)
    import faulthandler
    faulthandler.enable(log)
    import traceback
    sys.excepthook = lambda *a: log.write(traceback.format_exception(*a) and
                                          ''.join(traceback.format_exception(*a)))

    util.setup_appid()   # 通知显示程序名而不是"Python"（必须在 QApplication 之前）

    qapp = QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setFont(QFont('Microsoft YaHei', 9))
    qapp.setApplicationDisplayName('')   # 别让任务栏标题变成 "xxx — Python"

    from PyQt6.QtCore import QLockFile
    lock = QLockFile(os.path.join(util.APP_DIR, 'app.lock'))
    if not lock.tryLock(100):
        # 已经有一个在跑了。这里绝不能弹对话框——第二个实例会卡在那个框上不退出，
        # 变成占着内存的僵尸进程。改用会自动消失的气泡提示，提示完自己退出。
        try:
            tray = QSystemTrayIcon(make_tray_icon(), qapp)
            tray.show()
            tray.showMessage(util.APP_NAME, '已经在运行了（看右下角托盘图标）。',
                             QSystemTrayIcon.MessageIcon.Information, 3000)
            QTimer.singleShot(3500, qapp.quit)
            qapp.exec()
        except Exception:
            pass
        return

    try:
        app = DeskFolder(qapp)
    except (ValueError, OSError) as exc:
        QMessageBox.critical(None, '无法读取桌面布局', str(exc))
        return
    app.tray.showMessage(
        f'{util.APP_NAME} 已运行',
        '拖入快捷方式即可整理桌面。点击空白处展开，展开后右键管理。',
        QSystemTrayIcon.MessageIcon.Information, 4000)

    sys.exit(qapp.exec())


if __name__ == '__main__':
    main()
