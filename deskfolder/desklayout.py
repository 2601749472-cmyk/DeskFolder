"""Shared geometry in Qt logical desktop coordinates."""
import ctypes
import os

from PyQt6.QtWidgets import QApplication
from deskstore import read_json

GRID = 48
EDGE = 20
GAP = 6
ICON_SIZE = 48
PREVIEW_ICON_SIZE = 44
TILE_PADDING = 28
ICON_STEP = 56
ROW_SLACK = 96


def popup_grid(cfg, area, count, icon, names, head):
    """Keep common folders on one page, with up to six columns."""
    icon = ICON_SIZE
    cw, ch = icon+38, icon+38+22*bool(names)
    pad = 44+2*cfg.get('edge',EDGE)
    max_cols = max(1, min(6, (area.width()-pad)//cw))
    max_rows = max(1, min(5, (area.height()-pad-head-14)//ch))
    count = max(1, count)
    wanted = (max(2,count) if count <= 3 else 2 if count == 4 else
              3 if count <= 9 else 4 if count <= 12 else 5 if count <= 15 else 6)
    cols = min(max_cols, max(wanted, (count+max_rows-1)//max_rows))
    rows = min(max_rows, (count+cols-1)//cols)
    return icon, cw, ch, cols, rows


def popup_position(cfg, area, anchor, w, h, boxes):
    """The entire original tile stays inside the panel, including during animation."""
    from PyQt6.QtCore import QRect
    x,y,aw,ah = anchor
    cx,cy = x+(aw-w)//2, y+(ah-h)//2
    xs = {cx,x,x+aw-w}
    ys = {cy,y,y+ah-h}
    for a,b,u,v in boxes:
        xs.update((a-w-GAP,a+u+GAP))
        ys.update((b-h-GAP,b+v+GAP))
    candidates = {clamp(cfg,area,i,j,w,h) for i in xs for j in ys}
    def score(point):
        i,j = point
        rect = QRect(i,j,w,h)
        hits = [rect.intersected(QRect(*box)) for box in boxes]
        blocked = [r for r in hits if not r.isEmpty()]
        return (not rect.contains(QRect(*anchor)), len(blocked),
                sum(r.width()*r.height() for r in blocked),
                not clear(i,j,w,h,boxes), (i-cx)**2+(j-cy)**2, j,i)
    return min(candidates, key=score)


def row_spacing(boxes):
    """Use the actual horizontal gaps, allowing one pixel for rounding."""
    gaps = [b[0]-a[0]-a[2] for a,b in zip(boxes, boxes[1:])]
    if not gaps or min(gaps) < GAP or max(gaps)-min(gaps) > 1:
        return None
    return round(sum(gaps)/len(gaps))


def aligned_top(cfg, row, above, spacing, area):
    bottoms = [y+h for x,y,w,h in above
               if any(x < a+u and a < x+w for a,_,u,_ in row)]
    if not bottoms:
        return None
    target = max(bottoms) + spacing
    # Only adjust neighbouring rows. Preserve deliberately empty bands.
    if abs(target-row[0][1]) > cfg.get('grid',GRID):
        return None
    if target+max(b[3] for b in row) > area.bottom()+1-cfg.get('edge',EDGE):
        return None
    return target


def balanced_row(cfg, area, boxes):
    """Left coordinates for a packed row, in left-to-right order."""
    if len(boxes) < 3:
        return None
    edge = cfg.get('edge', EDGE)
    left, end = area.left()+edge, area.right()+1-edge
    # A neighbour's snap can win over the screen edge by half a grid step.
    reach = cfg.get('grid', GRID)//2
    if not (0 <= boxes[0][0]-left <= reach and
            0 <= end-boxes[-1][0]-boxes[-1][2] <= reach):
        return None
    spaces = len(boxes)-1
    free = end-left-sum(box[2] for box in boxes)
    # If another icon column would fit, the open space may be intentional.
    if not 0 <= free-spaces*GAP < ROW_SLACK:
        return None
    result = []
    x = left
    for i, (_, _, width, _) in enumerate(boxes):
        result.append(x + (free*i + spaces//2)//spaces)
        x += width
    return result


def screen(x, y):
    app = QApplication.instance()
    areas = [s.availableGeometry() for s in app.screens()]
    def distance(a):
        return max(a.left()-x, x-a.right(), 0)**2 + max(a.top()-y, y-a.bottom(), 0)**2
    return min(areas, key=distance)


def position(cfg, f):
    g = cfg.get('grid', GRID)
    ox, oy = cfg.get('origin', (12, 12))
    return ox + f['col']*g + f.get('dx', 0), oy + f['row']*g + f.get('dy', 0)


def store_position(cfg, f, x, y):
    g = cfg['grid']
    ox, oy = cfg['origin']
    c, r = round((x-ox)/g), round((y-oy)/g)
    f.update(col=c, row=r, dx=x-ox-c*g, dy=y-oy-r*g)


def fix_spacing(cfg):
    """Re-encode old grid coordinates without moving existing cards."""
    if (cfg.get('grid'),cfg.get('edge'),cfg.get('origin')) == (GRID,EDGE,[EDGE,EDGE]):
        return False
    folders = cfg.get('folders',[])
    points = [position(cfg,f) for f in folders]
    cfg.update(grid=GRID,edge=EDGE,origin=[EDGE,EDGE])
    for folder,(x,y) in zip(folders,points):
        store_position(cfg,folder,x,y)
    return True


def metrics(cfg, f, area):
    cols,rows = f.get('tile_cols',3),f.get('tile_rows',3)
    if not (isinstance(cols,int) and isinstance(rows,int) and
            1<=cols<=6 and 1<=rows<=6 and cols*rows>=3):
        cols,rows = 3,3
    return cols,rows,ICON_SIZE,*tile_size(cols,rows)


def tile_size(cols,rows):
    return TILE_PADDING+cols*ICON_STEP,TILE_PADDING+rows*ICON_STEP


def tile_grid(w,h):
    return max(1,(w-TILE_PADDING)//ICON_STEP),max(1,(h-TILE_PADDING)//ICON_STEP)


def resize_grid(origin,delta,area,edge,x,y,boxes):
    """Nearest legal size with a stationary top left and no displaced neighbours."""
    bounds = area.adjusted(edge,edge,-edge,-edge)
    goal = (origin[0]+delta.x()/ICON_STEP,origin[1]+delta.y()/ICON_STEP)
    def options():
        for c in range(1,7):
            for r in range(1,7):
                if c*r<3:
                    continue
                w,h = tile_size(c,r)
                if x+w>bounds.right()+1 or y+h>bounds.bottom()+1 or not clear(x,y,w,h,boxes):
                    continue
                yield c,r
    return min(options(),key=lambda pair:(
        sum((v-g)**2 for v,g in zip(pair,goal)),
        sum(abs(v-o) for v,o in zip(pair,origin))),default=origin)


def migrate_tiles(cfg, obstacles):
    """Enlarge once, placing edge tiles first to preserve nearby rows."""
    if cfg.get('tile_version',0) >= 1:
        return False
    boxes = list(obstacles)
    memo = cfg.get('memo', {})
    if memo.get('visible',True) and memo.get('x') is not None and memo.get('y') is not None:
        boxes.append((memo['x'],memo['y'],*memo_size(cfg)))
    def priority(f):
        x,y = position(cfg,f)
        area = screen(x,y)
        old = cfg.get('big_icon',58)+82
        return (not f.get('locked'), y, min(x-area.left(),area.right()+1-x-old))
    for f in sorted(cfg['folders'], key=priority):
        x,y = position(cfg,f)
        area = screen(x,y)
        w,h = metrics(cfg,f,area)[3:]
        point = place(cfg,area,x,y,w,h,boxes)
        if point is not None:
            store_position(cfg,f,*point)
        else:
            point = clamp(cfg,area,x,y,w,h)
        boxes.append((*point,w,h))
    cfg['tile_version'] = 1
    return True


def clamp(cfg, area, x, y, w, h):
    m = cfg.get('edge', EDGE)
    def bound(t, start, room):
        margin = min(m, max(0, room//2))
        return max(start+margin, min(t, start+room-margin))
    return bound(x, area.x(), area.width()-w), bound(y, area.y(), area.height()-h)


def clear(x, y, w, h, boxes):
    return all(x+w+GAP <= a or a+u+GAP <= x or y+h+GAP <= b or b+v+GAP <= y
               for a,b,u,v in boxes)


def place(cfg, area, x, y, w, h, boxes, *, drag=False, locked=False):
    """Choose the nearest feasible point among grid, work area and card edges."""
    x, y = clamp(cfg, area, x, y, w, h)
    if locked or (not drag and clear(x,y,w,h,boxes)):
        return x, y
    g = cfg.get('grid', GRID)
    ox, oy = cfg.get('origin', (EDGE,EDGE))
    left, top = clamp(cfg, area, area.x(), area.y(), w,h)
    right, bottom = clamp(cfg, area, area.right(), area.bottom(), w,h)
    xs, ys = {left,right}, {top,bottom}
    gx = min(right,max(left,ox + round((x-ox)/g)*g))
    gy = min(bottom,max(top,oy + round((y-oy)/g)*g))
    xs.add(gx)
    ys.add(gy)
    for a,b,u,v in boxes:
        xs.update((a-w-GAP,a+u+GAP))
        ys.update((b-h-GAP,b+v+GAP))
    def score(pt):
        i,j = pt
        # Prefer the exact gap near a neighbour, even when the grid is a few pixels closer.
        near_x = any(i in (a-w-GAP,a+u+GAP) and j < b+v and j+h > b for a,b,u,v in boxes)
        near_y = any(j in (b-h-GAP,b+v+GAP) and i < a+u and i+w > a for a,b,u,v in boxes)
        def cost(t, target, magnet):
            d = abs(t-target)
            return d*d - (g//2)**2 if magnet and d <= g//2 else d*d
        return (cost(i,x,near_x)+cost(j,y,near_y), (i-gx)**2+(j-gy)**2, i,j)
    candidates = ((i,j) for i in xs for j in ys if left<=i<=right and top<=j<=bottom
                  and clear(i,j,w,h,boxes))
    return min(candidates, key=score, default=None)


def memo_size(cfg):
    cell = 96
    first = (cfg.get('folders') or [{}])[0]
    head = 26 if first.get('show_title', cfg.get('show_title', True)) else 10
    return 44 + 4*cell, 44 + head + 3*(cell + 22*bool(cfg.get('show_names')))


def main_boxes(cfg):
    boxes = []
    folders = cfg.get('folders', [])
    for f in folders:
        x,y = position(cfg,f)
        area = screen(x,y)
        w,h = metrics(cfg,f,area)[3:]
        boxes.append((*clamp(cfg,area,x,y,w,h),w,h))
    memo = cfg.get('memo', {})
    if memo.get('visible',True) and memo.get('x') is not None and memo.get('y') is not None:
        boxes.append((memo['x'], memo['y'], *memo_size(cfg)))
    return boxes


def widget_data(directory, kind):
    try:
        return read_json(os.path.join(directory, kind+'widget.json'))
    except (OSError, ValueError):
        return {}


def widget_box(directory, kind):
    # A stored position alone does not establish that the widget is running.
    data = widget_data(directory, kind)
    if not all(isinstance(data.get(k),int) for k in ('hwnd','pid','x','y','width','height')):
        return None
    hwnd = ctypes.c_void_p(data['hwnd'])
    pid = ctypes.c_ulong()
    user = ctypes.windll.user32
    user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value != data['pid'] or not user.IsWindowVisible(hwnd):
        return None
    return tuple(data[k] for k in ('x','y','width','height'))


def publish(win):
    win.cfg.update(hwnd=int(win.winId()), pid=os.getpid(), width=win.width(),
                   height=win.height(), x=win.x(), y=win.y())



