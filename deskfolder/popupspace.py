"""Plan expansion without changing any persistent desktop coordinates."""
from dataclasses import dataclass
from math import ceil, hypot
from PyQt6.QtCore import QRect
from desklayout import EDGE, GAP, ICON_STEP, popup_grid


@dataclass
class Plan:
    panel: QRect
    icon: int
    cw: int
    ch: int
    cols: int
    rows: int


def empty_rects(bounds, obstacles, minimum):
    """Keep maximal empty rectangles, including strips beside and below a card."""
    free = [bounds]
    for box in obstacles:
        cut = box.adjusted(-GAP,-GAP,GAP,GAP)
        pieces = []
        for r in free:
            if not r.intersects(cut):
                pieces.append(r)
                continue
            for part in (QRect(r.x(),r.y(),cut.left()-r.left(),r.height()),
                         QRect(cut.right()+1,r.y(),r.right()-cut.right(),r.height()),
                         QRect(r.x(),r.y(),r.width(),cut.top()-r.top()),
                         QRect(r.x(),cut.bottom()+1,r.width(),r.bottom()-cut.bottom())):
                if min(part.width(),part.height()) >= minimum:
                    pieces.append(part)
        free = []
        for part in sorted(pieces,key=lambda v:v.width()*v.height(),reverse=True):
            if not any(other.contains(part) for other in free):
                free.append(part)
    return free


def choose(cfg, area, anchor, count, icon, names, head, obstacles):
    """Obstacles are (QRect, cost). A negative cost forbids covering a card."""
    margin = cfg.get('edge',EDGE)
    bounds = area.adjusted(margin,margin,-margin,-margin)
    obstacles = [(r,c) for r,c in obstacles if r.intersects(area)]
    boxes = [r for r,_ in obstacles]
    normal,_,_,ideal,_ = popup_grid(cfg,area,count,icon,names,head)
    n = max(count,1)
    ax,ay = anchor.center().x(),anchor.center().y()
    aw,ah = anchor.width(),anchor.height()
    shapes = []
    size = normal
    for level,pad in enumerate((38,18,ICON_STEP-size)):
        cw,ch = size+pad,size+pad+22*bool(names)
        for cols in range(1 if n==1 else 2,min(n,7)+1):
            for rows in range(1,min(6,ceil(n/cols))+1):
                pages = ceil(n/(cols*rows))
                w = max(aw,(34 if level==2 else 44)+cols*cw)
                inset = 18 if level==2 and pages==1 and not names and head==10 else 44
                h = max(ah,inset+head+rows*ch+(14 if pages>1 else 0))
                if w>bounds.width() or h>bounds.height():
                    continue
                # Do not mistake the original tile for an empty expansion area.
                if w==aw and h==ah and n>1:
                    continue
                penalty = 65*level + 21*abs(cols-ideal) + 3*max(0,cols*rows-n)
                if pages>1:
                    penalty += 280 + 90*(pages-2) + 4*(n-cols*rows)
                shapes.append((penalty,w,h,size,cw,ch,cols,rows))
    best = None
    result = None
    for attached in (True,False):
        spaces = empty_rects(bounds,boxes if attached else boxes+[anchor],min(aw,ah))
        for space in spaces:
            if attached and not space.contains(anchor):
                continue
            for penalty,w,h,size,cw,ch,cols,rows in shapes:
                if space.width()<w or space.height()<h:
                    continue
                x = max(space.x(),min(ax-(w-1)//2,space.right()+1-w))
                y = max(space.y(),min(ay-(h-1)//2,space.bottom()+1-h))
                panel = QRect(x,y,w,h)
                if attached and not panel.contains(anchor):
                    continue
                dx,dy = panel.center().x()-ax,panel.center().y()-ay
                distance = hypot(dx,dy)
                key = (penalty+distance*.42, distance, y,x)
                if best is None or key<best:
                    best,result = key,Plan(panel,size,cw,ch,cols,rows)
    if result:
        return result

    # No empty area: take a contiguous block containing the original tile.
    # Extend to full neighbouring edges when possible, never cover an editor.
    for penalty,w,h,size,cw,ch,cols,rows in sorted(shapes):
        if best and penalty >= best[0]:
            continue
        for x in (anchor.left(),anchor.right()+1-w,ax-(w-1)//2):
            for y in (anchor.top(),anchor.bottom()+1-h,ay-(h-1)//2):
                x0 = max(bounds.left(),min(x,bounds.right()+1-w))
                y0 = max(bounds.top(),min(y,bounds.bottom()+1-h))
                panel = QRect(x0,y0,w,h)
                if not panel.contains(anchor):
                    continue
                hits = [(r,c) for r,c in obstacles if panel.intersects(r)]
                if not hits or any(c<0 for _,c in hits):
                    continue
                block = QRect(panel)
                for r,c in hits:
                    if c==1:
                        block = block.united(r)
                if (bounds.contains(block) and block.width()-w<aw and block.height()-h<ah
                        and not any(block.intersects(r) and not panel.intersects(r) for r in boxes)):
                    panel = block
                distance = (panel.center()-anchor.center()).manhattanLength()
                key = (penalty+85*sum(c for _,c in hits)+distance*.08,
                       len(hits),panel.width()*panel.height(),panel.y(),panel.x())
                if best is None or key<best:
                    best,result = key,Plan(panel,size,cw,ch,cols,rows)
    if result:
        return result
    # Fully surrounded by protected windows: paginate within our own tile.
    size = normal
    cols = max(1,(aw-24)//(size+18))
    usable = ah-30-head-14
    if usable < size+12+22*bool(names):
        return Plan(QRect(anchor),size,(aw-24)//cols,ah-28,cols,1)
    rows = max(1,usable//(size+18+22*bool(names)))
    return Plan(QRect(anchor),size,(aw-24)//cols,usable//rows,cols,rows)
