"""Temporary application launcher for compact desktop folders."""
import math
import os

from PyQt6.QtCore import QPointF, Qt, QRect, QRectF, QPoint, QTimer, QVariantAnimation, QEasingCurve, QEvent
from PyQt6.QtGui import QPixmap, QPainterPath, QPainter, QColor, QFont, QPen
from PyQt6.QtWidgets import QWidget, QApplication
import desklayout as layout
import popupspace
from cardfocus import CardFocus
from util import APP_DIR

CENTER = Qt.AlignmentFlag.AlignCenter


def font(px, bold=False):
    f = QFont('Microsoft YaHei UI')
    f.setPixelSize(px)
    if bold:
        f.setWeight(QFont.Weight.DemiBold)
    return f


def draw_glass(p,frame,alpha):
    # Match the two equally bright pixel rows of the resting 1px stroke.
    # Interpolate their outer and inner coverage separately during motion.
    radius = min(44, min(frame.width(),frame.height())/4)
    rim = alpha + round((255-alpha)*105/255)
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255,255,255,rim))
    p.drawRoundedRect(frame.adjusted(0,0,-1,-1),radius,radius)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    p.setBrush(QColor(255,255,255,alpha))
    p.drawRoundedRect(frame.adjusted(2,2,-3,-3),radius-2,radius-2)
    p.restore()


def tile(p, owner, path, rect):
    pm = owner._icons.get((path, layout.ICON_SIZE))
    if pm is not None and not pm.isNull():
        p.drawPixmap(QRectF(rect), pm, QRectF(pm.rect()))
    else:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255,255,255,70))
        p.drawRoundedRect(QRectF(rect), rect.width()/4, rect.width()/4)


def preview_rects(w, h, n):
    """Keep fixed row-major slots on every page."""
    cols,rows = layout.tile_grid(w,h)
    step = layout.ICON_STEP
    size = layout.PREVIEW_ICON_SIZE
    for i in range(min(n,cols*rows)):
        row,col = divmod(i,cols)
        x = (w-size-(cols-1)*step)//2 + col*step
        y = (h-size-(rows-1)*step)//2 + row*step
        yield QRect(x,y,size,size)


def draw_page(p, owner, page):
    for i,rect in owner.preview_cells(page):
        path = owner.items[i][0]
        if i == owner._hover:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255,255,255,35))
            p.drawRoundedRect(rect.adjusted(-4,-4,4,4),10,10)
        if owner._press and owner._press['item']==i and not owner._press['moved']:
            rect = rect.adjusted(2,2,-2,-2)
        tile(p,owner,path,rect)
        mark = owner.folder.get('marks',{}).get(os.path.basename(path))
        if mark:
            owner._draw_mark(p,rect,mark)

def preview(p, owner):
    w, h = owner.width(), owner.height()
    pos = owner._page_pos
    if pos == owner.preview_page:
        draw_page(p, owner, owner.preview_page)
    else:
        p.save()
        clip = QPainterPath()
        radius = owner.corner_radius()
        clip.addRoundedRect(QRectF(2,2,w-4,h-4),radius,radius)
        p.setClipPath(clip)
        for page in range(math.floor(pos), math.ceil(pos)+1):
            offset = page-pos
            p.save()
            p.translate(0., offset*h)
            p.setOpacity(1.-abs(offset)**2)
            draw_page(p, owner, page)
            p.restore()
        p.restore()
    pages = math.ceil(len(owner.items)/owner.page_size())
    if pages>1:
        dots = min(3 if w<100 else 7,pages)
        start = min(pages-dots,max(0,pos-dots//2))
        p.setPen(Qt.PenStyle.NoPen)
        for i in range(dots):
            p.setBrush(QColor(255,255,255,105))
            p.drawEllipse(QPoint(w//2+(2*i-dots+1)*5,h-11),3,3)
        p.setBrush(QColor(255,255,255,245))
        p.drawEllipse(QPointF(w/2+(2*(pos-start)-dots+1)*5,h-11),3.,3.)
    if not owner.items:
        p.setPen(QPen(QColor(255,255,255,200), 2))
        center = QPoint(w//2,h//2)
        for v in (QPoint(10,0),QPoint(0,10)):
            p.drawLine(center-v,center+v)


class FolderPopup(QWidget):
    def __init__(self, owner):
        # Qt.Popup can disappear on deactivation before a reverse frame is painted.
        super().__init__(owner, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.owner = owner
        self.items = list(owner.items)
        self.page = 0
        self.hover = self.pressed = None
        self.in_menu = False
        self.dragging = False
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.timeout.connect(self.begin_drag)
        self.progress = 0.
        area = layout.screen(owner.x(),owner.y())
        cfg = owner.app.cfg
        obstacles = [(w.geometry(), 5 if w.is_locked() else 1)
                     for w in owner.app.wins if w is not owner and w.isVisible()]
        memo = getattr(owner.app,'memo',None)
        if memo and memo.isVisible():
            editing = memo.input.hasFocus() or memo._edit is not None or bool(memo.input.text())
            obstacles.append((memo.geometry(), -1 if editing else 12))
        box = layout.widget_box(APP_DIR,'music')
        if box:
            obstacles.append((QRect(*box), 7))
        anchor = owner.geometry()
        plan = popupspace.choose(cfg,area,anchor,len(self.items),owner.grid_metrics()[2],
                                 owner.show_names(),owner.head_height(),obstacles)
        self.panel = plan.panel
        self.canvas = self.panel.united(anchor)
        self.setGeometry(self.canvas)
        self.icon,self.cw,self.ch = plan.icon,plan.cw,plan.ch
        self.cols,self.rows = plan.cols,plan.rows
        self.capacity = self.cols*self.rows
        self.pages = max(1, math.ceil(len(self.items)/self.capacity))
        self.page = min(self.pages-1,owner.preview_page*owner.page_size()//self.capacity)
        w,h = self.panel.width(),self.panel.height()
        self.narrow = h<110
        self.labels = owner.show_names() and not self.narrow
        self.left = (w-self.cols*self.cw)//2
        self.top = (h-self.rows*self.ch+owner.head_height()-(14 if self.pages>1 else 0))//2
        if self.narrow:
            self.top = 4
        self.base_alpha = int(cfg.get('card_alpha',70))
        self.alpha = min(255,self.base_alpha+20)
        self.background = owner.build_bg((w,h),alpha=self.alpha)
        self.focus_effect = None
        start = owner.pos()-self.panel.topLeft()
        self.small = QRectF(owner.rect().translated(start))
        self.sources = {i:QRectF(r.translated(start)) for i,r in owner.preview_cells()}
        self.closing = False
        self.pending_launch = None
        self.armed = False
        self.anim = QVariantAnimation(self)
        self.anim.setStartValue(0.)
        self.anim.setEndValue(1.)
        self.anim.setDuration(320)
        self.anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.anim.valueChanged.connect(self._frame)
        self.anim.finished.connect(self._finished)

    def open(self):
        for card in self.owner.app.wins:
            if card.popup and card.popup is not self:
                card.popup.close()
        self.focus_effect = CardFocus(self,APP_DIR)
        self.show()
        self.raise_()
        self.activateWindow()
        # Present the first frame before clearing the desktop preview.
        self.repaint()
        self.owner.repaint()
        self.setFocus()
        QApplication.instance().installEventFilter(self)
        self.armed = True
        self.anim.start()

    def eventFilter(self,watched,event):
        if self.armed and not self.closing and not self.in_menu:
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
                if watched.window() is not self:
                    self.dismiss()
            elif kind == QEvent.Type.WindowDeactivate and watched is self:
                self.dismiss()
            elif kind == QEvent.Type.ApplicationStateChange and (
                    QApplication.applicationState() != Qt.ApplicationState.ApplicationActive):
                self.dismiss()
        return False

    def _frame(self,t):
        self.progress = t
        if self.focus_effect:
            self.focus_effect.frame(t)
        self.update()

    def dismiss(self):
        if self.closing:
            return
        self.cancel_drag()
        self.closing = True
        self.setToolTip('')
        self.hover = self.pressed = None
        # Reverse the current timeline, including a click during opening.
        elapsed = self.anim.currentTime()/self.anim.duration()
        if elapsed < .03:
            self.close()
            return
        self.anim.setDirection(QVariantAnimation.Direction.Backward)
        if self.anim.state() == QVariantAnimation.State.Stopped:
            self.anim.start()

    def _finished(self):
        if self.closing:
            self.close()
        # Keep the translucent native window fixed. Resizing its backing
        # store at either endpoint can briefly present a blank frame.

    def hideEvent(self,event):
        self.armed = False
        QApplication.instance().removeEventFilter(self)
        self.hold.stop()
        self.anim.stop()
        if self.focus_effect:
            self.focus_effect.restore()
            self.focus_effect = None
        if self.owner.popup is self:
            self.owner.popup = None
            self.owner.repaint()
        super().hideEvent(event)
        if self.pending_launch:
            path, self.pending_launch = self.pending_launch, None
            owner = self.owner
            QTimer.singleShot(0, lambda: owner.launch(path))

    def cells(self):
        start = self.page*self.capacity
        for i in range(min(self.capacity,len(self.items)-start)):
            yield start+i, QRect(self.left+i%self.cols*self.cw,self.top+i//self.cols*self.ch,self.cw,self.ch)

    def nav(self):
        if self.pages>1 and not self.narrow and self.panel.width()>=150:
            for direction, x in [(-1,19),(1,self.panel.width()-55)]:
                if 0 <= self.page+direction < self.pages:
                    yield ('page',direction), QRect(x,self.panel.height()-36,36,30)

    def hit(self,point):
        for key,rect in (*self.cells(),*self.nav()):
            if rect.contains(point):
                return key
        return None

    def icon_rect(self,r,size):
        offset = 6 if self.labels else (self.ch-self.icon)//2
        return QRect(r.x()+(self.cw-size)//2,r.y()+offset+(self.icon-size)//2,size,size)

    def moving_slots(self,t):
        source = {divmod(i,self.owner.grid_metrics()[0]):idx for i,idx in enumerate(self.sources)}
        target = {divmod(i,self.cols):idx for i,(idx,_) in enumerate(self.cells())}
        first = next(preview_rects(self.owner.width(),self.owner.height(),1))
        step = layout.ICON_STEP
        for row,col in source.keys() | target.keys():
            start = QRectF(first).translated(self.small.x()+col*step,self.small.y()+row*step)
            cell = QRect(self.left+col*self.cw,self.top+row*self.ch,self.cw,self.ch)
            end = self.icon_rect(cell,self.icon)
            rect = QRectF(*(x+(y-x)*t for x,y in zip(start.getRect(),end.getRect())))
            yield source.get((row,col)),target.get((row,col)),rect

    def blend_slot(self,p,old,new,rect,blend):
        # Add premultiplied colours on a clear layer. SourceOver directly
        # on the glass would expose 25% of the background at half blend.
        size = layout.ICON_SIZE
        # Qt truncates each 8-bit contribution. Compensate one step.
        weight = 1 + round(blend*255)
        layers = []
        for index,amount in ((old,257-weight),(new,weight)):
            part = QPixmap(size,size)
            part.fill(Qt.GlobalColor.transparent)
            painter = QPainter(part)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setOpacity(amount/256)
            tile(painter,self.owner,self.items[index][0],part.rect())
            painter.end()
            layers.append(part)
        layer,incoming = layers
        painter = QPainter(layer)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        painter.drawPixmap(0,0,incoming)
        painter.end()
        p.setOpacity(1.)
        p.drawPixmap(rect,layer,QRectF(layer.rect()))

    def transition(self,p,t):
        # Move each icon from its own grid slot, keeping it square throughout.
        def mix(a,b):
            return QRectF(*(x+(y-x)*t for x,y in zip(a.getRect(),b.getRect())))
        frame = mix(self.small,QRectF(0,0,self.panel.width(),self.panel.height()))
        alpha = round(self.base_alpha+(self.alpha-self.base_alpha)*t)
        draw_glass(p,frame,alpha)
        # Keep every trajectory in its row and column, even when the
        # expanded layout wraps an application onto a different row.
        p.save()
        clip = QPainterPath()
        radius = min(44, min(frame.width(),frame.height())/4)
        clip.addRoundedRect(frame.adjusted(2,2,-3,-3),radius-2,radius-2)
        p.setClipPath(clip)
        u = max(0.,min(1.,(t-.24)/.52))
        blend = u*u*(3.-2.*u)
        for old,new,rect in self.moving_slots(t):
            if old is not None and new is not None and old!=new and 0<blend<1:
                self.blend_slot(p,old,new,rect,blend)
                continue
            if old is not None and (old==new or blend<1):
                p.setOpacity(1. if old==new else 1.-blend)
                tile(p,self.owner,self.items[old][0],rect)
            if new is not None and old!=new and blend>0:
                p.setOpacity(blend)
                tile(p,self.owner,self.items[new][0],rect)
        p.restore()
        if not self.items:
            p.setOpacity((1-t))
            p.setPen(QPen(QColor(255,255,255,200),2))
            center = self.small.center().toPoint()
            for v in (QPoint(10,0),QPoint(0,10)):
                p.drawLine(center-v,center+v)

    def paintEvent(self,event):
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(self.panel.topLeft()-self.pos())
        t = self.progress
        if t == 0:
            p.translate(self.small.topLeft())
            self.owner.ensure_bg()
            if self.owner._bg:
                p.drawPixmap(0,0,self.owner._bg)
            preview(p,self.owner)
            p.end()
            return
        if t < 1:
            self.transition(p,t)
            p.setOpacity(max(0.,(t-.75)*4))
        else:
            p.drawPixmap(0,0,self.background)
        ink = QColor(38,34,28)
        if self.owner.show_title() and not self.narrow and self.panel.width()>=150:
            p.setFont(font(15,True))
            p.setPen(ink)
            p.drawText(26,38,p.fontMetrics().elidedText(
                self.owner.folder['name'],Qt.TextElideMode.ElideRight,self.panel.width()-94))
        if not self.items:
            p.setPen(ink)
            p.setFont(font(14))
            p.drawText(QRect(12,self.top,self.panel.width()-24,self.ch),CENTER,'拖图标进来')
        for i,r in self.cells():
            if self.dragging and i == self.pressed:
                p.setPen(QPen(QColor(255,255,255,155),1,Qt.PenStyle.DashLine))
                p.setBrush(QColor(255,255,255,20))
                p.drawRoundedRect(self.icon_rect(r,self.icon),12,12)
                continue
            path,name = self.items[i]
            if t == 1 and i == self.hover:
                p.setPen(Qt.PenStyle.NoPen)
                if self.dragging:
                    p.setPen(QPen(QColor(255,255,255,220),2))
                p.setBrush(QColor(255,255,255,75 if self.dragging else 60 if self.pressed==i else 35))
                p.drawRoundedRect(r.adjusted(1,1,-1,-1),17,17)
            size = self.icon-(5 if self.pressed==i else 0)
            if t == 1:
                tile(p,self.owner,path,self.icon_rect(r,size))
            if not self.labels:
                continue
            p.setPen(ink)
            p.setFont(font(12))
            label = p.fontMetrics().elidedText(name,Qt.TextElideMode.ElideRight,self.cw-6)
            text = QRect(r.x(),r.y()+self.icon+8,self.cw,22)
            p.setPen(QColor(255,255,255,170))
            p.drawText(text.translated(0,1),CENTER,label)
            p.setPen(ink)
            p.drawText(text,CENTER,label)
        if self.pages>1:
            p.setPen(Qt.PenStyle.NoPen)
            dots = min(3 if self.panel.width()<150 else 7,self.pages)
            start = min(self.pages-dots,max(0,self.page-dots//2))
            for i in range(dots):
                p.setBrush(QColor(255,255,255,245 if start+i==self.page else 100))
                p.drawEllipse(QPoint(self.panel.width()//2+(2*i-dots+1)*6,self.panel.height()-(11 if self.narrow else 22)),3,3)
            for key,r in self.nav():
                p.setPen(QPen(QColor(255,255,255,255 if self.hover==key else 165),1.7))
                tip = r.center()+QPoint(2*key[1],0)
                for dy in (-5,5):
                    p.drawLine(tip,tip+QPoint(-5*key[1],dy))
        if self.dragging:
            size = self.icon+8
            lifted = QRect(0,0,size,size)
            lifted.moveCenter(self.pointer)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0,0,0,45))
            p.drawRoundedRect(lifted.adjusted(-3,0,3,6),15,15)
            tile(p,self.owner,self.items[self.pressed][0],lifted)
        p.end()

    def begin_drag(self):
        if self.closing or not isinstance(self.pressed,int):
            return
        self.dragging = True
        self.setToolTip('')
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.update()

    def cancel_drag(self):
        self.hold.stop()
        self.dragging = False
        self.pressed = self.hover = None
        self.unsetCursor()
        self.update()

    def turn(self,delta):
        if self.closing:
            return
        self.page = max(0,min(self.pages-1,self.page+delta))
        if self.dragging:
            self.hover = self.hit(self.pointer)
        else:
            self.cancel_drag()
        self.update()

    def wheelEvent(self,e):
        delta = e.angleDelta().y() or e.angleDelta().x()
        if delta:
            self.turn(-1 if delta>0 else 1)

    def keyPressEvent(self,e):
        if e.key()==Qt.Key.Key_Escape:
            if self.dragging or self.hold.isActive():
                self.cancel_drag()
            else:
                self.dismiss()
        elif e.key() in (Qt.Key.Key_Left,Qt.Key.Key_PageUp):
            self.turn(-1)
        elif e.key() in (Qt.Key.Key_Right,Qt.Key.Key_PageDown):
            self.turn(1)
        else:
            super().keyPressEvent(e)

    def leaveEvent(self,e):
        self.hover = None
        self.update()
        super().leaveEvent(e)

    def mouseMoveEvent(self,e):
        if self.closing:
            return
        self.pointer = e.globalPosition().toPoint()-self.panel.topLeft()
        if self.hold.isActive() and (self.pointer-self.origin).manhattanLength() >= QApplication.startDragDistance():
            self.cancel_drag()
        self.hover = self.hit(self.pointer)
        if self.dragging:
            if not self.panel.contains(e.globalPosition().toPoint()) and e.buttons() & Qt.MouseButton.LeftButton:
                owner,idx = self.owner,self.pressed
                self.cancel_drag()
                # Release the overlay before entering the native drag loop.
                self.close()
                owner._drag_item_out(idx)
                return
            self.update()
            return
        self.setCursor(Qt.CursorShape.PointingHandCursor if self.hover is not None else Qt.CursorShape.ArrowCursor)
        self.setToolTip(self.items[self.hover][1] if isinstance(self.hover,int) else '')
        self.update()

    def contextMenuEvent(self,e):
        e.accept()
        if self.closing or self.progress<1 or self.in_menu or self.dragging:
            return
        point = e.globalPos()
        if not self.panel.contains(point):
            return
        key = self.hit(point-self.panel.topLeft())
        self.cancel_drag()
        self.setToolTip('')
        self.in_menu = True
        try:
            if isinstance(key,int):
                self.owner.item_menu(self,self.items[key][0],point)
            elif key is None:
                self.owner.folder_menu(point)
        finally:
            self.in_menu = False

    def mousePressEvent(self,e):
        if self.closing:
            return
        point = e.globalPosition().toPoint()-self.panel.topLeft()
        if not self.panel.contains(e.globalPosition().toPoint()):
            self.dismiss()
            return
        if self.progress < 1.:
            return
        if e.button()==Qt.MouseButton.LeftButton:
            self.pressed = self.hover = self.hit(point)
            if isinstance(self.pressed,int):
                self.origin = self.pointer = point
                self.hold.start(400)
            self.update()

    def mouseReleaseEvent(self,e):
        if self.closing or e.button()!=Qt.MouseButton.LeftButton:
            return
        self.hold.stop()
        if self.dragging:
            src = self.pressed
            dst = self.hit(e.globalPosition().toPoint()-self.panel.topLeft())
            self.cancel_drag()
            if isinstance(dst,int) and src!=dst and self.items==self.owner.items:
                self.owner.reorder(src,dst)
                self.items = list(self.owner.items)
            return
        key,self.pressed = self.pressed,None
        self.update()
        if key is None or key != self.hit(e.globalPosition().toPoint()-self.panel.topLeft()):
            return
        if isinstance(key,tuple):
            self.turn(key[1])
            return
        self.pending_launch = self.items[key][0]
        self.dismiss()
