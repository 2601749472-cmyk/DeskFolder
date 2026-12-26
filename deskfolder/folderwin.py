# -*- coding: utf-8 -*-
"""桌面文件夹窗口：无边框玻璃卡片，常驻桌面层（始终沉在其他窗口之下）。"""
import os
import shutil
import subprocess
import ctypes

from PyQt6.QtCore import QTimer, QFile, QVariantAnimation, QEasingCurve, QPoint, QRect, QRectF, QMimeData, Qt, QUrl
from PyQt6.QtGui import (QColor, QDrag, QFont,
                         QImage, QPainter, QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import QWidget, QMenu, QInputDialog, QMessageBox

import util
import desklayout as layout
from folderpopup import FolderPopup, draw_glass, preview, preview_rects
from util import icon_for, list_items, folder_dir, folder_path
# 这里刻意不导入 PIL：卡片背景改用 QPainter 直接画，
# PIL 只在真正要显示图标时才导入（见 to_qpixmap / 图标加载），
# 这样开机时卡片能在 PIL 被读进内存之前就先显示出来。

EXP_HEAD = 26
# 有了它，Windows 在卡片被点击时不会激活、也就不会把它提到最前面。
# （Qt 的 WindowDoesNotAcceptFocus 会自动带上它，这里再显式加一次双保险）
WS_EX_NOACTIVATE = 0x08000000

# Keep Qt in charge of the window procedure throughout the widget lifetime.
_user32 = ctypes.WinDLL('user32')
_user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
_user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]


def to_qpixmap(im):
    # 图标转换时才需要 PIL 的图已经被打开（im 由 util 提供）
    data = im.tobytes('raw', 'RGBA')
    qim = QImage(data, im.width, im.height, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qim.copy())


def send_to_bottom(hwnd):
    """把窗口压到 Z 序最底（仍在桌面壁纸/图标之上，被所有普通窗口盖住）。"""
    HWND_BOTTOM = 1
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
    _user32.SetWindowPos(
        hwnd, HWND_BOTTOM, 0, 0, 0, 0,
        SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)


class FolderWindow(QWidget):
    def __init__(self, app, folder):
        super().__init__()
        self.app = app
        self.folder = folder            # dict: name / col / row
        self.items = []                 # [(path, name)]
        self._icons = {}                # (path,size) -> QPixmap
        self._bg = None
        self._bg_key = None
        self._press = None              # {'pos','origin','item','moved'}
        self._grip = False
        self._resize_hold = QTimer(self)
        self._resize_hold.setSingleShot(True)
        self._resize_hold.timeout.connect(self._begin_resize)
        self._grip_anim = QVariantAnimation(self)
        self._grip_anim.setDuration(120)
        self._grip_anim.setStartValue(0.)
        self._grip_anim.setEndValue(1.)
        self._grip_anim.valueChanged.connect(lambda _:self.update())
        self._hover = None
        self.preview_page = 0
        self._page_pos = 0.
        self._slide = QVariantAnimation(self)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(self._scroll_frame)
        self._slide.finished.connect(self._scroll_done)
        self._wheel_delta = 0
        self.popup = None
        self._pending = []              # 还没加载的图标 [(path, size)]，开机时逐个填

        self.setWindowTitle(folder['name'])
        # WindowDoesNotAcceptFocus：点卡片时不允许它抢焦点（也就不会被提到最前面）
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                            Qt.WindowType.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        self.refresh()
        self._apply_exstyle()

    def _apply_exstyle(self):
        """扩展样式：不占任务栏 + 点击不激活（WS_EX_NOACTIVATE）。"""
        try:
            u = _user32
            hwnd = int(self.winId())
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            style = style | WS_EX_NOACTIVATE      # 点击时系统就不会把它顶到前面
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        except Exception:
            pass

    def _restore_if_minimized(self):
        if self.isMinimized():
            self.showNormal()

    def closeEvent(self, e):
        if self.popup:
            self.popup.close()
        super().closeEvent(e)

    # ------------------------------------------------------------ 数据
    @property
    def directory(self):
        return folder_dir(self.folder['name'])

    def refresh(self):
        if self.popup:
            self.popup.close()
        items = list_items(self.directory)
        order = self.folder.get('order') or []
        if order:
            rank = {n: i for i, n in enumerate(order)}
            items.sort(key=lambda t: (rank.get(os.path.basename(t[0]), 1 << 30),
                                      os.path.basename(t[0])))
        self.items = items
        self._slide.stop()
        cols,rows = layout.metrics(self.app.cfg,self.folder,None)[:2]
        self.preview_page = min(self.preview_page,max(0,(len(items)-1)//(cols*rows)))
        self._page_pos = float(self.preview_page)
        self._wheel_delta = 0
        self._icons.clear()
        self._queue_icons()             # 图标排队，稍后逐个加载（卡片先出来）
        self.apply_geometry()
        self.avoid_overlap()
        self._hover = None
        self.setToolTip('')
        self._bg_key = None
        self.update()

    def _queue_icons(self):
        """把还没加载的图标排成队（按显示顺序，先上后下、先左后右）。

        排的是全部项目，不只是当前可见的那一屏 —— 滚下去时才不会一片空白。
        """
        icon = self.grid_metrics()[2]
        need = [(p, icon) for p, _n in self.items]
        self._pending = [k for k in need if k not in self._icons]
        self.app.kick_icons()

    def load_some_icons(self, n=2):
        """加载最多 n 个待办图标；返回 True 表示还有剩余。

        开机时磁盘正忙，一次性把所有图标读进来会拖慢"卡片出现"的那一刻，
        所以改成卡片先显示、图标再一个一个补上去。
        """
        done = 0
        while self._pending and done < n:
            key = self._pending.pop(0)
            try:
                self._icons[key] = to_qpixmap(icon_for(key[0], key[1]))
            except Exception:
                self._icons[key] = QPixmap()
            done += 1
        if done:
            self.update()
            if self.popup:
                self.popup.update()
        return bool(self._pending)

    def apply_geometry(self):
        cfg = self.app.cfg
        x, y = layout.position(cfg, self.folder)
        area = layout.screen(x, y)
        w, h = self.folder_size()
        self.setFixedSize(w, h)
        self.move(*layout.clamp(cfg, area, x, y, w, h))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def show_title(self):
        """是否显示文件夹名称（本文件夹可覆盖全局默认）。"""
        return bool(self.folder.get('show_title',
                                    self.app.cfg.get('show_title', True)))

    def show_names(self):
        """是否在图标下面显示软件名。"""
        return bool(self.folder.get('show_names',
                                    self.app.cfg.get('show_names', False)))

    def is_locked(self):
        """这张卡片是否被"固定"（锁住位置，点着拖不动）。"""
        return bool(self.folder.get('locked'))

    def toggle_lock(self):
        """固定 / 取消固定，立刻写进配置。"""
        self.folder['locked'] = not self.is_locked()
        self.app.save()

    def head_height(self):
        return EXP_HEAD if self.show_title() else 10

    def grid_metrics(self):
        cols,rows = layout.tile_grid(self.width(),self.height())
        return cols,rows,layout.ICON_SIZE

    def page_size(self):
        cols,rows,_ = self.grid_metrics()
        return cols*rows

    def folder_size(self):
        cfg = self.app.cfg
        area = layout.screen(*layout.position(cfg, self.folder))
        return layout.metrics(cfg, self.folder, area)[3:]

    def relayout(self):
        """配置改了之后重排：重新算尺寸并刷新缓存背景。"""
        self.apply_geometry()
        self._bg_key = None
        self.update()

    # ------------------------------------------------------------ 布局
    def _scroll_frame(self, pos):
        self._page_pos = pos
        self.update()

    def _scroll_done(self):
        from PyQt6.QtGui import QCursor
        self._hover = self.hit_item(self.mapFromGlobal(QCursor.pos())) if self.underMouse() else None
        self.setToolTip(self.items[self._hover][1] if self._hover is not None else '')
        self.update()

    def preview_cells(self, page=None):
        start = (self.preview_page if page is None else page)*self.page_size()
        return enumerate(preview_rects(self.width(),self.height(),len(self.items)-start),start)

    def wheelEvent(self,e):
        e.accept()
        if self.popup or self._press or len(self.items)<=self.page_size():
            return
        delta = e.angleDelta().y() or e.angleDelta().x()
        threshold = 120
        if not delta:
            delta = e.pixelDelta().y() or e.pixelDelta().x()
            threshold = 60
        if self._wheel_delta*delta < 0:
            self._wheel_delta = 0
        self._wheel_delta += delta
        steps = int(self._wheel_delta/threshold)
        if not steps:
            return
        self._wheel_delta -= steps*threshold
        target = max(0,min((len(self.items)-1)//self.page_size(),self.preview_page-steps))
        if target == self.preview_page:
            return
        self.preview_page = target
        self._hover = None
        self.setToolTip('')
        self._slide.stop()
        pos = self._page_pos
        self._slide.setDuration(int(260 * min(1.4,abs(target-pos)**0.5)))
        self._slide.setStartValue(pos)
        self._slide.setEndValue(float(target))
        self._slide.start()

    def index_at(self, pos):
        return min(self.preview_cells(),key=lambda pair:(pair[1].center()-pos).manhattanLength(),
                   default=(0,None))[0]

    def reorder(self, from_idx, to_idx):
        """Exchange two occupied slots without closing the expanded view."""
        if from_idx == to_idx or not (0 <= from_idx < len(self.items) and 0 <= to_idx < len(self.items)):
            return
        self.items[from_idx], self.items[to_idx] = self.items[to_idx], self.items[from_idx]
        self.folder['order'] = [os.path.basename(p) for p, _ in self.items]
        self.app.save()
        self.update()

    def hit_item(self, pos):
        for idx, rect in self.preview_cells():
            if rect.contains(pos):
                return idx
        return None

    def corner_radius(self):
        """卡片圆角半径。44 是基准；卡片很小（比如 1×1）时按比例收一点，
        免得变成圆球。底图和空文件夹的虚线框都必须用这同一个值，
        两层弧线才同心，不然角上看着歪。"""
        return min(44, min(self.width(), self.height()) // 4)

    def build_bg(self, size=None, alpha=None):
        """磨砂卡片底：半透明白 + 圆角 + 高光边。

        不依赖壁纸文件（动态壁纸取不到静态图），透出的是窗口后面真实的东西。
        用 QPainter 直接画（不经过 PIL）：这是开机时第一帧要画的东西，
        必须能在 PIL 还没被导入之前画出来。
        """
        w, h = size or (self.width(), self.height())
        if w <= 0 or h <= 0:
            return QPixmap()
        if alpha is None:
            alpha = int(self.app.cfg.get('card_alpha', 70))

        pm = QPixmap(w, h)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        draw_glass(p, QRectF(0,0,w,h), alpha)
        p.end()
        return pm

    def ensure_bg(self):
        key = (self.x(), self.y(), self.width(), self.height(),
               self.app.wallpaper_version)
        if self._bg_key != key:
            self._bg = self.build_bg()
            self._bg_key = key

    def icon_pixmap(self, path, size):
        key = (path, size)
        if key not in self._icons:
            self._icons[key] = to_qpixmap(icon_for(path, size))
        return self._icons[key]

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, e):
        if self.popup and self.popup.isVisible():
            return  # 展开时透出壁纸，避免底下再叠一层缩略图
        self.ensure_bg()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._bg:
            p.drawPixmap(0, 0, self._bg)
        preview(p, self)
        self._draw_grip(p)
        p.end()

    def _near_grip(self,pos):
        dx,dy = self.width()-pos.x(),self.height()-pos.y()
        return not self.is_locked() and 0<dx<=34 and 0<dy<=34 and min(dx,dy)<=20

    def _show_grip(self,visible):
        if self._grip==visible:
            return
        self._grip = visible
        self.setCursor(Qt.CursorShape.SizeFDiagCursor if visible else Qt.CursorShape.PointingHandCursor)
        direction = QVariantAnimation.Direction
        self._grip_anim.setDirection(direction.Forward if visible else direction.Backward)
        if self._grip_anim.state()==QVariantAnimation.State.Stopped:
            self._grip_anim.start()

    def _draw_grip(self,p):
        resizing = self._press and self._press.get('resizing')
        opacity = 1. if resizing else self._grip_anim.currentValue()
        if not opacity or self.is_locked():
            return
        p.save()
        p.setOpacity(opacity)
        r = self.corner_radius()
        arc = QRectF(self.width()-2*r+5,self.height()-2*r+5,2*r-12,2*r-12)
        pen = QPen(QColor(255,255,255,245),3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(arc,-66*16,42*16)
        if resizing:
            box = QRect(0,0,64,30)
            box.moveCenter(self.rect().center())
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(18,33,51,210))
            p.drawRoundedRect(box,15,15)
            p.setPen(Qt.GlobalColor.white)
            f = QFont('Segoe UI')
            f.setPixelSize(14)
            f.setBold(True)
            p.setFont(f)
            c,r,_ = self.grid_metrics()
            p.drawText(box,Qt.AlignmentFlag.AlignCenter,f'{c} × {r}')
        p.restore()

    def _begin_resize(self):
        pr = self._press
        if not pr or 'grid' not in pr or self.is_locked():
            return
        pr['resizing'] = True
        pr['boxes'] = [r.getRect() for r in self._others_rects()]
        pr['area'] = layout.screen(self.x(),self.y())
        self._hover = None
        self.setToolTip('')
        self.update()

    def _resize_to(self,point):
        pr = self._press
        cols,rows = layout.resize_grid(pr['grid'],point-pr['pos'],pr['area'],
            layout.EDGE,self.x(),self.y(),pr['boxes'])
        if (cols,rows)==self.grid_metrics()[:2]:
            return
        self.setFixedSize(*layout.tile_size(cols,rows))
        self.preview_page = pr['first']//(cols*rows)
        self._page_pos = float(self.preview_page)
        self._wheel_delta = 0
        self.update()

    def _draw_mark(self, p, rect, mark):
        """设计感标记：细体大字水印式盖在图标中央，白字 + 柔和投影，无描边。"""
        s = rect.width()
        f = QFont('Microsoft YaHei Light')   # 细字重，Win10/11 自带；没有会自动回退
        f.setPixelSize(int(s * .8))

        path = QPainterPath()
        path.addText(0, 0, f, mark)
        br = path.boundingRect()
        dx = rect.center().x() - br.center().x()
        dy = rect.center().y() - br.center().y()

        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        # 两层低透明度投影叠加出柔和的落影，细字靠它和浅色图标拉开对比
        sh1 = QPainterPath(path)
        sh1.translate(dx + 1, dy + 2)
        p.setBrush(QColor(0, 0, 0, 55))
        p.drawPath(sh1)
        sh2 = QPainterPath(path)
        sh2.translate(dx + 2, dy + 4)
        p.setBrush(QColor(0, 0, 0, 35))
        p.drawPath(sh2)
        # 白字主体
        path.translate(dx, dy)
        p.setBrush(QColor(255, 255, 255, 248))
        p.drawPath(path)

    # ------------------------------------------------------------ 交互
    def send_bottom(self):
        """沉底；拖动中也沉——卡片不该盖住任何别的卡片（备忘录/音乐优先显示）。

        鼠标捕获不受 Z 序影响，沉底后拖动照常，只是穿过别的卡片时垫在下面。
        """
        hwnd = int(self.winId())
        self._restore_if_minimized()    # 被"显示桌面"收走了就先放回来
        if not self.isVisible():
            return
        send_to_bottom(hwnd)

    def leaveEvent(self, e):
        self._show_grip(False)
        self._hover = None
        self.setToolTip('')
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e):
        if self._page_pos != self.preview_page:
            return
        if e.button() == Qt.MouseButton.LeftButton:
            if self._near_grip(e.position().toPoint()):
                self._show_grip(True)
                self._press = dict(pos=e.globalPosition().toPoint(),grid=self.grid_metrics()[:2],
                                   first=self.preview_page*self.page_size(),item=None,moved=False)
                self._resize_hold.start(300)
                return
            idx = self.hit_item(e.position().toPoint())
            self._press = dict(pos=e.globalPosition().toPoint(), origin=self.pos(),
                               item=idx, path=self.items[idx][0] if idx is not None else None,
                               moved=False)
            self.update()

    def mouseMoveEvent(self, e):
        if self._page_pos != self.preview_page:
            return
        pr = self._press
        if pr and 'grid' in pr:
            if pr.get('resizing'):
                self._resize_to(e.globalPosition().toPoint())
            return
        if not (e.buttons() & Qt.MouseButton.LeftButton):
            self._show_grip(self._near_grip(e.position().toPoint()))
            idx = self.hit_item(e.position().toPoint())
            if idx != self._hover:
                self._hover = idx
                self.setToolTip(self.items[idx][1] if idx is not None else '')
                self.update()
            return
        if not pr:
            return
        delta = e.globalPosition().toPoint() - pr['pos']
        if not pr['moved'] and delta.manhattanLength() < 6:
            return
        if self.is_locked():
            # 固定了：位置不动，图标也不甩出去。
            # 但要记下"动过"，否则松手会被当成单击、把软件打开了。
            pr['moved'] = True
            return
        pr['moved'] = True
        if pr['item'] is not None:
            return  # Compact icons are click-only.
        self.setWindowOpacity(0.86)
        self.move(pr['origin'] + delta)
        self._bg_key = None
        self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            if self._press is None and self.rect().contains(e.position().toPoint()):
                if self._page_pos != self.preview_page:
                    self._slide.stop()
                    self._page_pos = float(self.preview_page)
                self.open_folder()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._resize_hold.stop()
        if self._press and 'grid' in self._press:
            if self._press.get('resizing'):
                self._press['boxes'] = [r.getRect() for r in self._others_rects()]
                self._resize_to(e.globalPosition().toPoint())
                c,r,_ = self.grid_metrics()
                if (c,r)!=self._press['grid']:
                    self.folder.update(tile_cols=c,tile_rows=r)
                    layout.store_position(self.app.cfg,self.folder,self.x(),self.y())
                    self.app.save()
            self._press = None
            self._show_grip(False)
            self.update()
            return
        pr, self._press = self._press, None
        self.update()
        self.setWindowOpacity(1.0)
        self.send_bottom()
        if not pr:
            return
        if pr['moved']:
            if pr['item'] is None and not self.is_locked():
                self.snap_back()
            return
        pos = e.position().toPoint()
        idx = pr['item']
        if not self.rect().contains(pos) or idx != self.hit_item(pos):
            return
        if idx is not None:
            if self.items[idx][0] == pr['path']:
                self.launch(pr['path'])
        else:
            self.open_folder()

    def open_folder(self):
        if not self.popup:
            self._hover = None
            self.setToolTip('')
            self.popup = FolderPopup(self)
            self.popup.open()

    def _drag_item_out(self, idx):
        """把文件夹里的一个项目拖到桌面（或任意文件夹）。

        用系统原生 OLE 拖拽，带 Move 语义：接收方（Explorer 桌面）多半会直接搬走文件。
        仅由接收方执行移动。接收方只复制时保留原件。
        拖到空白处取消时，文件留在文件夹里。
        """
        if idx >= len(self.items):
            return
        path, _name = self.items[idx]
        if not os.path.exists(path):
            return
        drag = QDrag(self)
        md = QMimeData()
        if util.is_link(path):
            # Virtual entries are meaningful only to another DeskFolder.
            md.setData('application/x-deskfolder-special',path.encode('utf8'))
        else:
            md.setUrls([QUrl.fromLocalFile(path)])
        drag.setMimeData(md)
        size = self.grid_metrics()[2]
        pm = self.icon_pixmap(path, size)
        drag.setPixmap(pm)
        drag.setHotSpot(QPoint(pm.width() // 2, pm.height() // 2))

        try:
            drag.exec(Qt.DropAction.MoveAction, Qt.DropAction.MoveAction)
        finally:
            if not os.path.lexists(path):
                self.forget_item(path)
                self.refresh()

    def avoid_overlap(self):
        if not self.is_locked():
            self._place(self.x(), self.y(), drag=False)

    def _others_rects(self):
        rects = [w.frameGeometry() for w in self.app.wins if w is not self]
        memo = getattr(self.app, 'memo', None)
        if memo is not None and memo.isVisible():
            rects.append(memo.frameGeometry())
        rects.extend(QRect(*box) for box in self.app.music_boxes())
        return rects

    def _place(self, x, y, drag):
        cfg = self.app.cfg
        area = layout.screen(x, y)
        w, h = layout.metrics(cfg, self.folder, area)[3:]
        boxes = [r.getRect() for r in self._others_rects()]
        point = layout.place(cfg, area, x, y, w, h, boxes, drag=drag)
        if point is not None and point != layout.position(cfg, self.folder):
            layout.store_position(cfg, self.folder, *point)
            self.app.save()
        self.apply_geometry()
        self._bg_key = None
        self.update()

    def snap_back(self):
        if self.is_locked():
            self.apply_geometry()
            return
        self._place(self.x(), self.y(), drag=True)
        self.app.balance_rows()

    # ------------------------------------------------------------ 动作
    def launch(self, path):
        # 系统入口项（此电脑/回收站等）交给 explorer 打开
        tgt = util.link_target(path)
        if tgt:
            try:
                subprocess.Popen(['explorer', tgt])
                return
            except Exception as ex:
                QMessageBox.warning(self, '无法打开', f'{tgt}\n{ex}')
                return
        try:
            os.startfile(path)
        except Exception:
            try:
                subprocess.Popen([path], shell=True)
            except Exception as ex:
                QMessageBox.warning(self, '无法打开', str(ex))

    def add_path(self, path):
        if not path or not os.path.exists(path):
            return
        dest_dir = self.directory
        base = os.path.basename(path.rstrip('\\'))
        dest = os.path.join(dest_dir, base)
        n = 2
        while os.path.exists(dest):
            stem, ext = os.path.splitext(base)
            dest = os.path.join(dest_dir, f'{stem} ({n}){ext}')
            n += 1
        try:
            shutil.move(path, dest)
        except Exception as ex:
            QMessageBox.warning(self, '移入失败', f'{path}\n{ex}')
            return
        self.append_to_order(os.path.basename(dest))   # 新拖进来的排到最后
        self.refresh()

    def append_to_order(self, name):
        """把某个图标记到顺序表的最末尾。

        顺序表为空时先按当前显示顺序补齐——这样原有图标一个都不动，
        只有新来的落在最后（以前是什么都没记，新文件按名字插到中间去了）。
        """
        order = [n for n in (self.folder.get('order') or [])]
        if not order:
            order = [os.path.basename(p) for p, _n in self.items]
        order = [n for n in order if n != name]
        order.append(name)
        self.folder['order'] = order
        self.app.save()

    def move_out(self, path):
        if util.is_link(path):      # 系统入口项没有"移出"意义，直接从文件夹移除
            self.remove_item(path)
            return
        desktop = self.app.desktop_dir()
        dest = os.path.join(desktop, os.path.basename(path))
        n = 2
        while os.path.exists(dest):
            stem, ext = os.path.splitext(os.path.basename(path))
            dest = os.path.join(desktop, f'{stem} ({n}){ext}')
            n += 1
        try:
            shutil.move(path, dest)
        except Exception as ex:
            QMessageBox.warning(self, '移出失败', str(ex))
        self.refresh()

    # ------------------------------------------------------------ 拖放
    def dragEnterEvent(self, e):
        special = isinstance(e.source(),FolderWindow) and e.mimeData().hasFormat('application/x-deskfolder-special')
        if e.source() is self or not (special or e.mimeData().hasUrls()):
            e.ignore()
            return
        action = (Qt.DropAction.MoveAction if isinstance(e.source(),FolderWindow)
                  else e.proposedAction())
        e.setDropAction(action)
        e.accept()

    def dragMoveEvent(self, e):
        self.dragEnterEvent(e)

    def dropEvent(self, e):
        if e.source() is self:
            e.ignore()
            return
        mine = os.path.normcase(os.path.abspath(self.directory))
        if isinstance(e.source(),FolderWindow) and e.mimeData().hasFormat('application/x-deskfolder-special'):
            path = bytes(e.mimeData().data('application/x-deskfolder-special')).decode('utf8')
            if util.is_link(path) and any(path==p for p,_ in e.source().items):
                self.add_path(path)
        for u in e.mimeData().urls():
            path = u.toLocalFile()
            if path and os.path.normcase(os.path.abspath(os.path.dirname(path))) != mine:
                self.add_path(path)
        if isinstance(e.source(),FolderWindow):
            e.setDropAction(Qt.DropAction.MoveAction)
        else:
            e.setDropAction(Qt.DropAction.CopyAction)
        e.accept()

    # ------------------------------------------------------------ 菜单
    def contextMenuEvent(self, e):
        e.accept()

    def folder_menu(self, point):
        m = QMenu(self)
        m.addAction('刷新', self.refresh)
        lock = m.addAction('固定位置（防误拖）')
        lock.setCheckable(True)
        lock.setChecked(self.is_locked())
        lock.triggered.connect(lambda _c: self.toggle_lock())
        self._add_special_menu(m)
        m.addAction('打开文件夹目录', lambda: os.startfile(self.directory))
        m.addSeparator()
        m.addAction('重命名…', self.rename)
        m.addAction('清空文件夹', self.clear_items)
        m.addSeparator()
        m.addAction('删除文件夹', self.delete_folder)
        m.exec(point)
        m.deleteLater()

    def item_menu(self, popup, path, point):
        if not os.path.lexists(path):
            self.refresh()
            return
        action = False
        if not util.is_link(path):
            action = util.show_shell_menu(int(popup.winId()),path,point.x(),point.y())
        if not action:
            menu = QMenu(popup)
            commands = {menu.addAction(label):verb for label,verb in
                        [('打开','open'),('重命名','rename'),('删除','delete'),('属性','properties')]}
            action = commands.get(menu.exec(point))
            menu.deleteLater()
        if action=='open':
            self.launch(path)
        elif action=='properties':
            if not os.path.exists(path):
                self.refresh()
                return
            info = os.stat(path)
            QMessageBox.information(popup,'属性',f'{path}\n{info.st_size:,} 字节')
        elif action=='rename':
            old = util.display_name(path)
            name,ok = QInputDialog.getText(popup,'重命名','名称',text=old)
            if ok and name and name!=old:
                self.rename_item(path,name)
        elif action=='delete':
            self.remove_item(path)
        elif not os.path.exists(path):
            self.refresh()

    def rename_item(self,path,name):
        old = os.path.basename(path)
        suffix = old[len(util.display_name(path)):]
        name = name.strip()
        if suffix and not name.lower().endswith(suffix.lower()):
            name += suffix
        if not name or name==suffix or name in ('.','..') or any(c in name for c in '<>:"/\\|?*') or name.endswith('.'):
            QMessageBox.warning(self,'重命名','文件名无效')
            return
        try:
            os.rename(path,os.path.join(self.directory,name))
        except OSError as ex:
            QMessageBox.warning(self,'重命名失败',str(ex))
            return
        self.folder['order'] = [name if p==path else os.path.basename(p) for p,_ in self.items]
        marks = self.folder.get('marks',{})
        if old in marks:
            marks[name] = marks.pop(old)
        self.app.save()
        self.refresh()

    def _add_special_menu(self, menu):
        """添加系统入口：此电脑 / 回收站等（桌面上原来的图标不受影响）。"""
        sm = menu.addMenu('添加系统入口')
        for name, target in util.SPECIALS.items():
            # 注意：非勾选的 QAction 的 triggered 不带参数（checkable 的才带 bool）
            sm.addAction(name,
                         lambda n=name, t=target: self.add_special(n, t))

    def add_special(self, name, target):
        util.write_link(self.directory, name, target)
        self.refresh()

    def set_mark(self, path, text=None):
        """给图标打字标记；text='' 直接清除，None 弹输入框。"""
        key = os.path.basename(path)
        marks = self.folder.setdefault('marks', {})
        if text is None:
            cur = marks.get(key, '')
            text, ok = QInputDialog.getText(self, '图标标记',
                                            '在图标角上打一个字（留空清除）：',
                                            text=cur)
            if not ok:
                return
            text = text.strip()
        if text:
            marks[key] = text[:1]
        else:
            marks.pop(key, None)
        self.app.save()
        self.update()

    def remove_item(self, path):
        """从文件夹移除：送回收站（可还原），绝不硬删。"""
        if os.path.lexists(path) and not QFile.moveToTrash(path)[0]:
            QMessageBox.warning(self,'无法移入回收站','操作失败，未永久删除。')
            return
        self.forget_item(path)
        self.refresh()

    def forget_item(self,path):
        name = os.path.basename(path)
        self.folder['order'] = [os.path.basename(p) for p,_ in self.items if p!=path]
        self.folder.get('marks',{}).pop(name,None)
        self.app.save()

    def clear_items(self):
        yes = QMessageBox.StandardButton.Yes
        if QMessageBox.question(
                self, '确认',
                f'清空「{self.folder["name"]}」？\n里面的项目会移入回收站（可还原）。',
                yes | QMessageBox.StandardButton.No) != yes:
            return
        left = []
        for p, _ in list(self.items):
            if not (os.path.isfile(p) or os.path.isdir(p)):
                continue
            if not util.trash(p):
                left.append(p)      # 送不进回收站就原样留着，绝不硬删
        self.refresh()
        if left:
            QMessageBox.information(self, '没有删干净',
                                    f'{len(left)} 个项目没能送进回收站，已原样保留。')

    def rename(self):
        old = self.folder['name']
        name, ok = QInputDialog.getText(self, '重命名', '文件夹名称：', text=old)
        if not ok or not name.strip() or name == old:
            return
        name = name.strip()
        try:
            util.check_name(name, self.app.cfg, self.folder)
        except ValueError as exc:
            QMessageBox.warning(self, '无法重命名', str(exc))
            return
        od, nd = self.directory, folder_path(name)
        try:
            os.rename(od, nd)
        except Exception as ex:
            # 改名失败就保持原样，绝不把配置改了留一个空文件夹
            QMessageBox.warning(self, '重命名失败', f'{od}\n→ {nd}\n{ex}')
            return
        self.folder['name'] = name
        self.setWindowTitle(name)
        self.app.save()
        self.refresh()

    def delete_folder(self):
        name = self.folder['name']
        yes = QMessageBox.StandardButton.Yes
        if QMessageBox.question(self, '确认',
                                f'删除文件夹「{name}」？\n里面的项目会移动到桌面。',
                                yes | QMessageBox.StandardButton.No) != yes:
            return
        directory = self.directory
        try:
            for path, _ in list_items(directory):
                self.move_out(path)
                if os.path.lexists(path):
                    QMessageBox.warning(self, '已停止删除', '有项目未移出，已保留卡片和剩余文件。')
                    return
            os.rmdir(directory)  # 只有目录确实为空才移除卡片
        except OSError as exc:
            QMessageBox.warning(self, '已保留卡片', str(exc))
            return
        self.app.remove_folder(self)
