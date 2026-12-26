# -*- coding: utf-8 -*-
"""桌面备忘录卡片（从 desktop-memo 移植）。

原来那份是 HTML + Electron 的独立小应用；这里把它做成 DeskFolder 里的一张卡片：
白底大圆角、橙色「N 项待办」标题、18px 空心态方框勾选、勾上划掉移入「已完成」。
数据直接存在 DeskFolder 的 config.json 里（cfg['memo']），不再单独一个应用。
"""
import time

from PyQt6.QtCore import QEvent, QRect, QRectF, Qt
from PyQt6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QPainter,
                         QPainterPath, QPalette, QPen, QPixmap)
from PyQt6.QtWidgets import (QColorDialog, QLineEdit, QMenu, QWidget,
                             QMessageBox, QInputDialog)

from folderwin import send_to_bottom
import desklayout as layout
from util import music_widget_rect

# ---------------------------------------------------------------- 尺寸
S = 0                   # 卡片四周的透明边距。原来留 14px 是给投影用的，
                        # 投影已去掉就归零：窗口边缘 = 卡片边缘，
                        # 这样按网格对齐时和文件夹卡片的间距才对得上。
PAD_X, PAD_T, PAD_B = 20, 18, 12
HEAD_H = 32             # 标题行
ROW_MIN = 44            # 单行待办的高度（原设计实测值）
ADD_H = 44              # 底部「添加待办」行
FOOT_H = 24             # 已完成页底部说明
EMPTY_H = 72            # 空状态高度
CB = 18                 # 勾选框边长
GAP = 14                # 勾选框与文字的间距
DEL_W = 22              # 行尾删除按钮占位

# ---------------------------------------------------------------- 颜色
TITLE = QColor(245, 164, 41)          # #F5A429 橙（整套视觉的锚点，别改）
TITLE_DONE = QColor(121, 180, 115)    # #79B473 绿
TEXT = QColor(27, 27, 27)             # #1b1b1b 默认文字色

# 右键「文字颜色」的预设（透明背景 + 深色壁纸时白字才看得清）
TEXT_COLORS = [
    ('深灰（默认）', '#1b1b1b'),
    ('纯黑', '#000000'),
    ('白色', '#ffffff'),
    ('亮橙', '#f5a429'),
    ('浅黄', '#ffe9a8'),
]




def _font(px, bold=False):
    f = QFont('Microsoft YaHei')
    f.setPixelSize(px)
    f.setBold(bold)
    return f


class MemoCard(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        st = app.cfg.setdefault('memo', {})
        st.setdefault('items', [])
        st.setdefault('view', 'todo')
        st.setdefault('text_color', TEXT.name())    # #1b1b1b，右键可改
        self.state = st

        self._press = None            # 左键按下时记的状态（用于区分单击 / 拖动）
        self._hit = None              # 按下时命中的位置类型
        self._hover = None            # 鼠标悬停在第几行（决定要不要画 ×）
        self._rows = []               # 已算好的行（含各块矩形）
        self._list_h = EMPTY_H
        self._content_h = 240
        self._scroll = 0
        self._scroll_max = 0
        self._edit = None             # 就地编辑用的输入框
        self._edit_item = None
        self._pill_rect = QRect()
        self._plus_rect = QRect()
        self._add_rect = QRect()

        self.setWindowTitle('备忘录')
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
                            Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)

        self.input = QLineEdit(self)
        self.input.setPlaceholderText('添加待办…')
        self.input.setFont(_font(15))
        self.input.returnPressed.connect(self.add_from_input)
        self.apply_text_style()

        self.relayout()
        self.show()
        self.send_bottom()

    # ------------------------------------------------------------ 尺寸
    def cw(self):
        return layout.memo_size(self.app.cfg)[0]

    def fixed_h(self):
        return layout.memo_size(self.app.cfg)[1]

    def rad(self):
        """卡片圆角：和文件夹卡片（folderwin.build_bg）用同一套公式，
        这样两张卡放在一起弧度才对得上。"""
        return min(44, max(8, min(self.cw(), self._content_h) // 4))

    # ------------------------------------------------------------ 文字颜色
    def text_color(self):
        c = QColor(str(self.state.get('text_color') or TEXT.name()))
        return c if c.isValid() else QColor(TEXT)

    def ink(self, alpha=255):
        """文字色 + 指定透明度。半透明背景上所有说明文字都跟着文字色走，
        这样用户换成白字，辅助信息也不会糊成一片黑。"""
        c = self.text_color()
        c.setAlpha(alpha)
        return c

    def contrast(self):
        """和文字色反着的那个颜色（勾选框里打勾用）。"""
        return QColor(255, 255, 255) if self.text_color().lightness() < 128 \
            else QColor(30, 30, 30)

    def set_text_color(self, color):
        c = QColor(color)
        if not c.isValid():
            return
        self.state['text_color'] = c.name()
        self.app.save()
        self.apply_text_style()
        self.update()

    def pick_text_color(self):
        c = QColorDialog.getColor(self.text_color(), self, '选择文字颜色')
        if c.isValid():
            self.set_text_color(c)

    def apply_text_style(self):
        """输入框跟着文字色走（QLineEdit 不吃 paintEvent，只能给样式表）。"""
        tc = self.text_color().name()
        self.input.setStyleSheet(
            f'QLineEdit{{border:none;background:transparent;color:{tc};'
            'selection-background-color:#F5A429;selection-color:#ffffff;}')
        pal = self.input.palette()
        pal.setColor(QPalette.ColorRole.PlaceholderText, self.ink(130))
        self.input.setPalette(pal)

    # ------------------------------------------------------------ 数据
    def items(self):
        return self.state.setdefault('items', [])

    def todo(self):
        return [it for it in self.items() if not it.get('done')]

    def done(self):
        return sorted([it for it in self.items() if it.get('done')],
                      key=lambda it: it.get('doneAt', 0), reverse=True)

    def view(self):
        return 'done' if self.state.get('view') == 'done' else 'todo'

    def visible_items(self):
        return self.done() if self.view() == 'done' else self.todo()

    def add_todo(self, text):
        text = (text or '').strip()
        if not text:
            return
        self.items().append({'id': int(time.time() * 1000),
                             'text': text[:200], 'done': False})
        self.state['view'] = 'todo'
        self._scroll = 0
        self.app.save()
        self.relayout()

    def add_from_input(self):
        self.add_todo(self.input.text())
        self.input.clear()
        self.input.setFocus()

    def toggle(self, item):
        """勾上 / 取消勾选。按原项目硬约束：数据同步改完立刻重排，不依赖动画回调。"""
        item['done'] = not item.get('done')
        if item['done']:
            item['doneAt'] = int(time.time() * 1000)
        else:
            item.pop('doneAt', None)
        self.app.save()
        self.relayout()

    def delete(self, item):
        try:
            self.items().remove(item)
        except ValueError:
            pass
        self.app.save()
        self.relayout()

    def clear_done(self):
        n = len(self.done())
        if not n:
            return
        r = QMessageBox.question(
            self, '清空已完成', f'删除 {n} 条已完成记录？\n（删除后不能还原）',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if r == QMessageBox.StandardButton.Yes:
            self.state['items'] = [it for it in self.items() if not it.get('done')]
            self.app.save()
            self.relayout()

    def show_view(self, v):
        self.state['view'] = 'done' if v == 'done' else 'todo'
        self._scroll = 0
        self.app.save()
        self.relayout()

    def toggle_lock(self):
        self.state['locked'] = not bool(self.state.get('locked'))
        self.app.save()

    def is_locked(self):
        return bool(self.state.get('locked'))

    def hide_card(self):
        self.finish_edit()
        self.app.set_memo_visible(False)

    def prompt_add(self):
        text, ok = QInputDialog.getText(self, '添加待办', '要做的事：')
        if ok:
            self.add_todo(text)

    def focus_input(self):
        if self.view() != 'todo':
            self.show_view('todo')
        self.input.setFocus()

    # ------------------------------------------------------------ 布局
    def relayout(self):
        fm = QFontMetrics(_font(15))
        text_w = self.cw() - PAD_X * 2 - CB - GAP - DEL_W
        items = self.visible_items()

        rows, y = [], 0
        for it in items:
            br = fm.boundingRect(QRect(0, 0, text_w, 4000),
                                 int(Qt.TextFlag.TextWordWrap), it.get('text', ''))
            h = max(ROW_MIN, br.height() + 20)
            rows.append({'item': it, 'top': y, 'h': h, 'th': br.height()})
            y += h

        natural = y
        chrome = (PAD_T + HEAD_H +
                  (FOOT_H if self.view() == 'done' else ADD_H) + PAD_B)
        # 高度固定 = 一张 3 行 4 列的文件夹卡片；列表区把剩下的空间全吃掉，
        # 条目多了就滚（右边有滚动条），卡片本身不再往上长。
        self._content_h = max(chrome + ROW_MIN, self.fixed_h())
        self._list_h = self._content_h - chrome
        self._scroll_max = max(0, natural - self._list_h)
        self._scroll = max(0, min(self._scroll, self._scroll_max))

        self.setFixedSize(self.cw() + S * 2, self._content_h + S * 2)

        # 行矩形（窗口坐标，已算进滚动偏移）
        x0, list_top = S + PAD_X, S + PAD_T + HEAD_H
        self._rows = []
        for r in rows:
            top = list_top + r['top'] - self._scroll
            row_rect = QRect(x0, top, self.cw() - PAD_X * 2, r['h'])
            cb_y = top + max(10, (r['h'] - CB) // 2)
            text_x = x0 + 2 + CB + GAP
            self._rows.append({
                'item': r['item'], 'row': row_rect,
                'cb': QRect(x0 + 2, cb_y, CB, CB),
                'text': QRect(text_x, top + (r['h'] - r['th']) // 2,
                              text_w, r['th']),
                'del': QRect(x0 + self.cw() - PAD_X * 2 - 16,
                             top + (r['h'] - 16) // 2, 16, 16),
            })

        # 底部添加行 / 输入框
        add_top = list_top + self._list_h
        self._add_rect = QRect(x0, add_top, self.cw() - PAD_X * 2, ADD_H)
        self.input.setGeometry(x0 + 26, add_top,
                               self.cw() - PAD_X * 2 - 30, ADD_H)
        self.input.setVisible(self.view() == 'todo')

        # 位置
        sx, sy = self.state.get('x'), self.state.get('y')
        if sx is None or sy is None:
            scr = self.app.screen_rect()
            sx = scr.width() - self.width() - 36
            sy = 420          # 右上角通常被文件夹卡片占着，放它下面
            self.state['x'], self.state['y'] = sx, sy
            self.app.save()
        nx, ny = self._snap_xy(int(sx), int(sy))
        self._move_clamped(nx, ny)
        if (nx, ny) != (int(sx), int(sy)):
            # 启动吸附把卡片挪了就把新位置写回配置，别让 config 里留旧坐标
            self.state['x'], self.state['y'] = nx, ny
            self.app.save()
        self.update()

    def _move_clamped(self, x, y):
        self.move(*layout.clamp(self.app.cfg, layout.screen(x,y), x,y,self.width(),self.height()))

    def _snap_xy(self, x, y, drag=False):
        cfg = self.app.cfg
        boxes = [w.geometry().getRect() for w in self.app.wins]
        rect = music_widget_rect(cfg)
        if rect:
            boxes.append(rect)
        return layout.place(cfg,layout.screen(x,y),x,y,self.width(),self.height(),boxes,
                            drag=drag, locked=self.state.get('locked',False)) or (
                                self.state['x'],self.state['y'])
    def snap_back(self):
        """松手吸附到桌面网格（和文件夹卡片的 snap_back 同一套算法）。"""
        x, y = self._snap_xy(self.x(), self.y(), drag=True)
        self._move_clamped(x, y)
        self.state['x'], self.state['y'] = self.x(), self.y()
        self.app.save()
        self.app.balance_rows()

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        card = QRectF(S, S, self.cw(), self._content_h)
        alpha = int(self.app.cfg.get('card_alpha', 70))   # 和文件夹卡片同一档透明度
        rad = self.rad()

        # 卡片底色：半透明白，直接透出桌面（不再是那块不透明白板）。
        # 不画投影：卡片透明之后，影子会变成一圈更大的半透明板露在卡片外面
        # （浅色壁纸上特别明显，用户看着就像下面还压了一层）。
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, alpha))
        p.drawRoundedRect(card, rad, rad)
        # 一圈很淡的高光边：透明背景上靠它把卡片轮廓勾出来
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(255, 255, 255, 150), 1))
        p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)

        x0 = S + PAD_X
        head_y = S + PAD_T
        done_view = self.view() == 'done'
        n_todo, n_done = len(self.todo()), len(self.done())

        # 标题
        if done_view:
            title = f'{n_done} 项已完成'
        else:
            title = f'{n_todo} 项待办' if n_todo else '暂无待办'
        p.setFont(_font(15, True))
        p.setPen(TITLE_DONE if done_view else TITLE)
        p.drawText(QRect(x0 + 2, head_y, 200, 22),
                   int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   title)

        # 右侧：切换胶囊 + ＋
        pill_text = '‹ 待办' if done_view else f'已完成 {n_done}'
        pf = _font(12)
        pfm = QFontMetrics(pf)
        pill_w = pfm.horizontalAdvance(pill_text) + 20
        self._pill_rect = QRect(int(x0 + self.cw() - PAD_X * 2 - 24 - pill_w),
                                head_y + 1, int(pill_w), 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.ink(28))
        p.drawRoundedRect(QRectF(self._pill_rect), 11, 11)
        p.setFont(pf)
        p.setPen(self.ink(170))
        p.drawText(self._pill_rect, Qt.AlignmentFlag.AlignCenter, pill_text)

        self._plus_rect = QRect(x0 + self.cw() - PAD_X * 2 - 18, head_y + 2, 18, 18)
        p.setPen(QPen(self.ink(170), 1.7))
        cx, cy = self._plus_rect.center().x() + 0.5, self._plus_rect.center().y() + 0.5
        p.drawLine(int(cx - 5), int(cy), int(cx + 5), int(cy))
        p.drawLine(int(cx), int(cy - 5), int(cx), int(cy + 5))

        # 列表
        list_top = S + PAD_T + HEAD_H
        p.save()
        p.setClipRect(QRect(x0, list_top, self.cw() - PAD_X * 2, self._list_h))
        if not self._rows:
            p.setFont(_font(13))
            p.setPen(self.ink(150))
            txt = '还没有已完成的事' if done_view else '还没有待办，在下面写第一件事'
            p.drawText(QRect(x0, list_top, self.cw() - PAD_X * 2, self._list_h),
                       Qt.AlignmentFlag.AlignCenter, txt)
        for i, r in enumerate(self._rows):
            self._paint_row(p, i, r)
        p.restore()

        # 滚动条（内容装不下才出现，画在右侧留白里，不压文字）
        if self._scroll_max > 0:
            track_h = self._list_h - 6
            if track_h >= 12:
                total = self._scroll_max + self._list_h
                thumb = max(24, int(track_h * self._list_h / max(1, total)))
                ty = (list_top + 3 +
                      int((track_h - thumb) * (self._scroll /
                                               max(1, self._scroll_max))))
                bw = 4
                sx = self.cw() - PAD_X + 8
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(self.ink(34))          # 轨道：几乎看不见
                p.drawRoundedRect(QRectF(sx, list_top + 3, bw, track_h),
                                  bw / 2, bw / 2)
                p.setBrush(self.ink(115))          # 滑块
                p.drawRoundedRect(QRectF(sx, ty, bw, thumb), bw / 2, bw / 2)

        # 底部
        if done_view:
            p.setFont(_font(11))
            p.setPen(self.ink(150))
            p.drawText(QRect(x0, list_top + self._list_h + 4,
                             self.cw() - PAD_X * 2, FOOT_H - 6),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       '勾选左侧方框可移回待办 · 点 × 删除')
        else:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.ink(22))
            p.drawRoundedRect(QRectF(self._add_rect.adjusted(0, 6, 0, -2)), 12, 12)
            # 行首的 ＋
            p.setPen(QPen(self.ink(160), 1.7))
            ax = self._add_rect.x() + 13
            ay = self._add_rect.center().y()
            p.drawLine(ax - 5, ay, ax + 5, ay)
            p.drawLine(ax, ay - 5, ax, ay + 5)

    def _paint_row(self, p, i, r):
        it = r['item']
        done = bool(it.get('done'))
        hovered = (self._hover == i)

        if hovered:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.ink(24))
            p.drawRoundedRect(QRectF(r['row'].adjusted(-4, 2, 4, -2)), 12, 12)

        # 勾选框
        cb = QRectF(r['cb'])
        if done:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(self.text_color())
            p.drawRoundedRect(cb, 5, 5)
            path = QPainterPath()
            path.moveTo(cb.x() + 4.6, cb.y() + 9.2)
            path.lineTo(cb.x() + 7.4, cb.y() + 12.2)
            path.lineTo(cb.x() + 13.4, cb.y() + 4.8)
            p.setPen(QPen(self.contrast(), 1.8,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        else:
            p.setPen(QPen(self.ink(130), 1.5))
            p.setBrush(self.ink(20))
            p.drawRoundedRect(cb, 5, 5)

        # 文字
        f = _font(15)
        f.setStrikeOut(done)
        p.setFont(f)
        p.setPen(self.ink(150) if done else self.text_color())
        p.drawText(r['text'],
                   int(Qt.TextFlag.TextWordWrap |
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                   it.get('text', ''))

        # 悬停时的删除 ×
        if hovered:
            d = QRectF(r['del'])
            p.setPen(QPen(self.ink(160), 1.6,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            c = d.center()
            p.drawLine(int(c.x() - 4), int(c.y() - 4), int(c.x() + 4), int(c.y() + 4))
            p.drawLine(int(c.x() + 4), int(c.y() - 4), int(c.x() - 4), int(c.y() + 4))

    # ------------------------------------------------------------ 鼠标
    def _hit_test(self, pos):
        if self._pill_rect.contains(pos):
            return {'kind': 'pill'}
        if self.view() == 'todo' and self._plus_rect.contains(pos):
            return {'kind': 'plus'}
        list_top = S + PAD_T + HEAD_H
        list_rect = QRect(S + PAD_X, list_top,
                          self.cw() - PAD_X * 2, self._list_h)
        for i, r in enumerate(self._rows):
            if list_rect.contains(pos) and r['row'].contains(pos):
                if QRect(r['row'].x(), r['row'].y(), 44, r['row'].height()).contains(pos):
                    return {'kind': 'cb', 'item': r['item'], 'index': i,
                            'text_rect': r['text']}
                if r['del'].contains(pos) and self._hover == i:
                    return {'kind': 'del', 'item': r['item'], 'index': i,
                            'text_rect': r['text']}
                if r['text'].contains(pos):
                    return {'kind': 'text', 'item': r['item'], 'index': i,
                            'text_rect': r['text']}
                return {'kind': 'body', 'item': r['item'], 'index': i,
                        'text_rect': r['text']}
        if self.view() == 'todo' and self._add_rect.contains(pos):
            return {'kind': 'add'}
        return {'kind': 'body'}

    def mousePressEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pos = e.position().toPoint()
        self.finish_edit()
        self._hit = self._hit_test(pos)
        self._press = {'pos': e.globalPosition().toPoint(),
                       'origin': self.pos(), 'moved': False}

    def mouseMoveEvent(self, e):
        if self._press:
            delta = e.globalPosition().toPoint() - self._press['pos']
            if not self._press['moved'] and delta.manhattanLength() < 6:
                return
            self._press['moved'] = True
            if self.is_locked():
                return
            self.setWindowOpacity(0.86)      # 和文件夹卡片拖动时同一档透明度
            self.move(self._press['origin'] + delta)
            return

        pos = e.position().toPoint()
        list_top = S + PAD_T + HEAD_H
        list_rect = QRect(S + PAD_X, list_top,
                          self.cw() - PAD_X * 2, self._list_h)
        idx = None
        if list_rect.contains(pos):        # 滚出列表区的行不认（不然悬停会错行）
            for i, r in enumerate(self._rows):
                if r['row'].contains(pos):
                    idx = i
                    break
        if idx != self._hover:
            self._hover = idx
            self.update()
        hit = self._hit_test(pos)['kind']
        if hit in ('cb', 'del', 'pill', 'plus', 'add'):
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        elif hit == 'text':
            self.setCursor(Qt.CursorShape.IBeamCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def leaveEvent(self, e):
        if self._hover is not None:
            self._hover = None
            self.update()

    def mouseReleaseEvent(self, e):
        pr, self._press = self._press, None
        self.setWindowOpacity(1.0)
        self.send_bottom()
        if not pr or e.button() != Qt.MouseButton.LeftButton:
            return
        if pr['moved']:
            # 和文件夹卡片一样：松手吸附到网格，不再留在一个"半格"的位置上
            self.snap_back()
            return
        hit = self._hit or {'kind': 'body'}
        kind = hit.get('kind')
        if kind == 'cb':
            self.toggle(hit['item'])
        elif kind == 'del':
            self.delete(hit['item'])
        elif kind == 'pill':
            self.show_view('todo' if self.view() == 'done' else 'done')
        elif kind in ('plus', 'add'):
            self.input.setFocus()

    def mouseDoubleClickEvent(self, e):
        hit = self._hit_test(e.position().toPoint())
        if hit.get('kind') in ('text', 'cb') and hit.get('item'):
            self.start_edit(hit['item'], hit['text_rect'])

    def wheelEvent(self, e):
        if self._scroll_max <= 0:
            return
        step = 44 if e.angleDelta().y() < 0 else -44
        new = max(0, min(self._scroll + step, self._scroll_max))
        if new != self._scroll:
            self._scroll = new
            self.relayout()

    # ------------------------------------------------------------ 就地编辑
    def start_edit(self, item, rect):
        self.finish_edit()
        ed = QLineEdit(self)
        ed.setText(item.get('text', ''))
        ed.setFont(_font(15))
        # 编辑框要保证看得清：深色字 → 米白底；浅色字 → 深色底
        bg = '#fffdf8' if self.text_color().lightness() < 128 \
            else 'rgba(30,30,34,235)'
        ed.setStyleSheet(
            f'QLineEdit{{border:1px solid #F5A429;border-radius:6px;'
            f'background:{bg};color:{self.text_color().name()};padding:0 6px;}}')
        ed.setGeometry(rect.adjusted(-4, -4, 4, 4))
        ed.installEventFilter(self)
        ed.returnPressed.connect(lambda: self.finish_edit(True))
        ed.editingFinished.connect(lambda: self.finish_edit(True))
        ed.show()
        ed.setFocus()
        ed.selectAll()
        self._edit, self._edit_item = ed, item

    def eventFilter(self, obj, ev):
        if obj is self._edit and ev.type() == QEvent.Type.KeyPress and \
                ev.key() == Qt.Key.Key_Escape:
            self.finish_edit(False)
            return True
        return super().eventFilter(obj, ev)

    def finish_edit(self, commit=True):
        ed, item = self._edit, self._edit_item
        self._edit, self._edit_item = None, None
        if ed is None:
            return
        txt = ed.text().strip()
        ed.hide()
        ed.deleteLater()
        if not commit or item is None:
            return
        if txt and txt != item.get('text'):
            item['text'] = txt[:200]
            self.app.save()
            self.relayout()

    # ------------------------------------------------------------ 右键菜单
    @staticmethod
    def _swatch(hexv):
        """颜色小方块，放在「文字颜色」菜单项左边当色标。"""
        pm = QPixmap(14, 14)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor(120, 120, 120, 160), 1))
        p.setBrush(QColor(hexv))
        p.drawRoundedRect(QRectF(1, 1, 12, 12), 3, 3)
        p.end()
        return QIcon(pm)

    def contextMenuEvent(self, e):
        self.finish_edit()
        hit = self._hit_test(e.pos())
        m = QMenu(self)
        m.setStyleSheet(
            'QMenu{background:#2b2b30;color:#eee;border:1px solid #444;padding:4px;}'
            'QMenu::item{padding:7px 24px;border-radius:4px;}'
            'QMenu::item:selected{background:#3f6fb5;}')

        item = hit.get('item')
        if item is not None:
            m.addAction('编辑…', lambda: self.start_edit(item, hit['text_rect']))
            m.addAction('标记为未完成' if item.get('done') else '标记为已完成',
                        lambda: self.toggle(item))
            m.addAction('删除这条', lambda: self.delete(item))
            m.addSeparator()

        m.addAction('添加待办…', self.prompt_add)
        m.addAction('查看待办' if self.view() == 'done' else '查看已完成',
                    lambda: self.show_view('todo' if self.view() == 'done' else 'done'))
        if self.done():
            m.addAction('清空已完成', self.clear_done)
        m.addSeparator()

        # 背景是透明的，文字色得能自己调，不然换张壁纸就看不见了
        cm = m.addMenu('文字颜色')
        cm.setStyleSheet(m.styleSheet())
        cur = self.text_color().name().lower()
        for label, hexv in TEXT_COLORS:
            a = cm.addAction(self._swatch(hexv), label)
            a.setCheckable(True)
            a.setChecked(cur == hexv.lower())
            a.triggered.connect(lambda _c, v=hexv: self.set_text_color(v))
        cm.addSeparator()
        cm.addAction('自定义…', self.pick_text_color)
        m.addSeparator()

        lk = m.addAction('固定位置（防误拖）')
        lk.setCheckable(True)
        lk.setChecked(self.is_locked())
        lk.triggered.connect(lambda _c: self.toggle_lock())

        m.addAction('隐藏备忘录卡片', self.hide_card)
        m.exec(e.globalPos())

    # ------------------------------------------------------------ 窗口行为
    def send_bottom(self):
        """沉到 Z 序最底（和文件夹卡片一样，永远待在桌面层）。"""
        try:
            if self.isMinimized():
                self.showNormal()
            send_to_bottom(int(self.winId()))
        except Exception:
            pass


