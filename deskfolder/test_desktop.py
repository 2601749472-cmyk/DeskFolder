"""Run directly with the development Python. All files live in a temporary directory."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtCore import QRect
        import desklayout
        import deskstore
        cls.layout = desklayout
        cls.store = deskstore
        cls.area = QRect(0, 0, 1920, 1040)
        cls.left = QRect(-1600, -100, 1600, 900)

    def setUp(self):
        self.cfg = dict(grid=48, origin=[20,20], edge=20, big_icon=58, show_title=False)

    def test_fixed_icons_at_edges_and_under_pressure(self):
        from PyQt6.QtCore import QRect
        from folderpopup import preview_rects
        from popupspace import choose
        for old in (32,48,58,72):
            self.cfg['big_icon'] = old
            self.assertEqual(self.layout.metrics(self.cfg,{},self.area),(3,3,48,196,196))
            self.assertEqual(self.layout.memo_size(self.cfg),(428,342))
        for r in preview_rects(196,196,9):
            self.assertEqual((r.width(),r.height()),(44,44))
        for x in (20,1704):
            for y in (20,824):
                anchor = QRect(x,y,196,196)
                for count in (1,9,11,18,49):
                    for names in (False,True):
                        plan=choose(self.cfg,self.area,anchor,count,32,names,26,[])
                        self.assertEqual(plan.icon,48)
                        self.assertTrue(self.area.adjusted(20,20,-20,-20).contains(plan.panel))
                        self.assertGreaterEqual(plan.cw,56)
                        self.assertGreaterEqual(plan.ch,56+22*names)

    def test_shell_icon_bounds(self):
        from PIL import Image, ImageDraw
        from util import _blank_document, _normalize_icon
        im=Image.new('RGBA',(256,256))
        draw=ImageDraw.Draw(im)
        draw.rectangle((2,2,253,253),outline=(255,255,255,70))
        draw.rectangle((104,116,151,139),fill='blue')
        self.assertEqual(_normalize_icon(im,48).getbbox(),(0,12,48,36))
        self.assertFalse(_blank_document(im))
        im=Image.new('RGBA',(256,256))
        ImageDraw.Draw(im).rectangle((45,17,211,238),fill=(245,248,250,255))
        self.assertTrue(_blank_document(im))

    def test_compact_context_and_recycle_failure(self):
        from unittest.mock import Mock
        from folderwin import FolderWindow
        event,folder = Mock(),Mock()
        FolderWindow.contextMenuEvent(folder,event)
        event.accept.assert_called_once()
        folder.item_menu.assert_not_called()
        with tempfile.TemporaryDirectory() as directory:
            sample = Path(directory,'test.txt')
            sample.write_text('keep')
            with patch('folderwin.QFile.moveToTrash',return_value=(False,'')), patch('folderwin.QMessageBox.warning'):
                FolderWindow.remove_item(folder,str(sample))
            self.assertEqual(sample.read_text(),'keep')
            folder.forget_item.assert_not_called()

    def test_tile_sizes_and_resize(self):
        from PyQt6.QtCore import QPoint,QRect
        from folderpopup import preview_rects
        from popupspace import choose
        for cols in range(1,7):
            for rows in range(1,7):
                if cols*rows<3:
                    continue
                grid = cols,rows
                delta = QPoint((cols-3)*56,(rows-3)*56)
                self.assertEqual(self.layout.resize_grid((3,3),delta,self.area,20,20,20,[]),grid)
                w,h = self.layout.tile_size(*grid)
                self.assertEqual(self.layout.tile_grid(w,h),grid)
                folder = dict(tile_cols=cols,tile_rows=rows)
                self.assertEqual(self.layout.metrics(self.cfg,folder,self.area),(*grid,48,w,h))
                cells = list(preview_rects(w,h,90))
                self.assertEqual(len(cells),cols*rows)
                self.assertEqual(cells[-1].getRect(),(w-64,h-64,44,44))
                anchor = QRect(1900-w,1020-h,w,h)
                plan = choose(self.cfg,self.area,anchor,39,48,False,10,[])
                self.assertTrue(self.area.contains(plan.panel))
                self.assertTrue(plan.panel.contains(anchor))
        resize = self.layout.resize_grid
        for delta in (QPoint(-300,-300),QPoint(-200,-56),QPoint(-56,-200)):
            c,r = resize((3,3),delta,self.area,20,20,20,[])
            self.assertGreaterEqual(c*r,3)
        self.assertEqual(resize((3,3),QPoint(900,900),self.area,20,20,20,[]),(6,6))
        self.assertEqual(resize((3,3),QPoint(900,900),self.area,20,1704,824,[]),(3,3))
        self.assertEqual(resize((3,3),QPoint(168,168),self.area,20,20,20,
                                [(222,20,196,196)]),(3,6))

    def test_fixed_spacing_preserves_positions(self):
        folders = [dict(col=3,row=2,dx=-4,dy=7),dict(col=-18,row=6)]
        cfg = dict(folders=folders,grid=32,origin=[6,6],edge=6)
        before = [self.layout.position(cfg,f) for f in folders]
        self.assertTrue(self.layout.fix_spacing(cfg))
        self.assertEqual((cfg['grid'],cfg['edge'],cfg['origin']),(48,20,[20,20]))
        self.assertEqual(before,[self.layout.position(cfg,f) for f in folders])
        self.assertFalse(self.layout.fix_spacing(cfg))
        fresh = dict(folders=[])
        self.layout.fix_spacing(fresh)
        self.assertEqual(self.layout.position(fresh,dict(col=0,row=0)),(20,20))

    def test_popup_positions(self):
        from PyQt6.QtCore import QRect
        pos = self.layout.popup_position
        tiles = [(20,20,140,140),(166,20,140,140),(20,166,140,140),(166,166,140,140)]
        self.assertEqual(pos(self.cfg,self.area,tiles[0],302,312,tiles[1:]),(20,20))
        self.assertEqual(pos(self.cfg,self.area,tiles[3],474,312,tiles[:3]),(166,166))
        self.assertEqual(pos(self.cfg,self.area,(1760,20,140,140),560,312,[]),(1340,20))
        self.assertEqual(pos(self.cfg,self.area,(890,450,140,140),560,312,[]),(680,364))
        for screen in (self.area,self.left):
            corner = (screen.right()-159,screen.bottom()-159,140,140)
            pt = pos(self.cfg,screen,corner,560,312,[])
            panel = QRect(*pt,560,312)
            self.assertTrue(screen.contains(panel))
            self.assertTrue(panel.contains(QRect(*corner)))

    def test_popup_capacity(self):
        grid = self.layout.popup_grid
        self.assertEqual(grid(self.cfg,self.area,18,58,False,10),(48,86,86,6,3))
        self.assertEqual(grid(self.cfg,self.area,7,58,False,10)[3:],(3,3))
        self.assertEqual(grid(self.cfg,self.area,60,58,True,26)[3:],(6,5))

    def test_open_into_free_space(self):
        from PyQt6.QtCore import QRect
        from popupspace import choose
        anchor=QRect(866,20,196,196)
        boxes=[QRect(x,20,196,196) for x in (452,664,1068)]
        boxes.append(QRect(1472,20,428,342))
        plan=choose(self.cfg,self.area,anchor,18,58,False,10,[(b,1) for b in boxes])
        self.assertEqual((plan.cols,plan.rows,plan.icon),(6,3,48))
        self.assertTrue(self.area.contains(plan.panel))
        self.assertFalse(any(plan.panel.intersects(b) for b in boxes+[anchor]))

    def test_full_desktop(self):
        from PyQt6.QtCore import QRect
        from popupspace import choose
        boxes=[QRect(20+i*202,20+j*202,196,196) for i in range(9) for j in range(5)]
        anchor=boxes.pop(22)
        protected=anchor.translated(0,-202)
        plan=choose(self.cfg,self.area,anchor,18,58,False,10,
                    [(b,-1 if b==protected else 1) for b in boxes])
        self.assertTrue(plan.panel.contains(anchor))
        self.assertFalse(plan.panel.intersects(protected))
        self.assertGreaterEqual(plan.cols*plan.rows,18)
        self.assertEqual(sum(plan.panel.intersects(b) for b in boxes),1)
        safe=choose(self.cfg,self.area,anchor,18,58,False,10,[(b,-1) for b in boxes])
        self.assertEqual(safe.panel,anchor)
        self.assertEqual((plan.icon,safe.icon),(48,48))

    def test_wheel_uses_absolute_item_indices(self):
        from unittest.mock import Mock
        from PyQt6.QtCore import QPoint,QPointF
        from folderwin import FolderWindow
        folder=Mock(spec=FolderWindow)
        folder.items=[(str(i),str(i)) for i in range(13)]
        folder._press=folder.popup=None
        folder.page_size.return_value=9
        folder._slide=Mock()
        folder._page_pos=0.
        folder.preview_page=folder._wheel_delta=0
        folder.width.return_value=folder.height.return_value=196
        folder.preview_cells=lambda: FolderWindow.preview_cells(folder)
        folder.hit_item=lambda p: FolderWindow.hit_item(folder,p)
        event=Mock()
        event.position.return_value=QPointF(5,5)
        for delta,page in [(-60,0),(-60,1),(-120,1),(120,0)]:
            event.angleDelta.return_value=QPoint(0,delta)
            FolderWindow.wheelEvent(folder,event)
            self.assertEqual(folder.preview_page,page)
            cells=list(folder.preview_cells())
            self.assertEqual(len(cells),4 if page else 9)
            self.assertEqual(folder.hit_item(cells[0][1].center()),9*page)

    def test_balanced_row(self):
        boxes = [(20,20,812,342),(838,20,428,342),(1272,20,140,342),(1472,20,428,342)]
        target = [20,856,1308,1472]
        self.assertEqual(self.layout.balanced_row(self.cfg,self.area,boxes),target)
        boxes[-1] = (1454,20,428,342)
        self.assertEqual(self.layout.balanced_row(self.cfg,self.area,boxes),target)
        self.assertIsNone(self.layout.balanced_row(self.cfg,self.area,boxes[:-1]))
        self.assertIsNone(self.layout.balanced_row(self.cfg,self.area,boxes[:2]+boxes[-1:]))

    def test_vertical_spacing(self):
        top = [(20,20,428,246),(500,20,908,246),(1460,20,428,342)]
        gap = self.layout.row_spacing(top)
        self.assertEqual(gap,52)
        align = self.layout.aligned_top
        self.assertEqual(align(self.cfg,[(20,308,428,246)],top,gap,self.area),318)
        top.append((20,318,428,246))
        self.assertEqual(align(self.cfg,[(20,596,428,342)],top,gap,self.area),616)
        self.assertIsNone(align(self.cfg,[(20,720,428,150)],top,gap,self.area))

    def test_compact_spacing(self):
        boxes = [(20,20,332,342)]
        for start, expected in [((356,20),(358,20)), ((20,356),(20,368))]:
            point = self.layout.place(self.cfg,self.area,*start,332,342,boxes,drag=True)
            self.assertEqual(point, expected)

    def test_edges(self):
        for x in range(1420, 1940, 17):
            for y in range(620, 1060, 23):
                boxes = [(1230,530,332,342), (1420,155,332,342)]
                pos = self.layout.place(self.cfg,self.area,x,y,332,342,boxes,drag=True)
                self.assertIsNotNone(pos)
                self.assertTrue(self.layout.clear(*pos,332,342,boxes))
                self.assertEqual(self.layout.clamp(self.cfg,self.area,*pos,332,342),pos)
        self.assertIsNone(self.layout.place(self.cfg,self.area,20,20,332,342,[(0,0,1920,1040)]))

    def test_secondary_screen(self):
        f = dict(cols=18,rows=9,show_names=True)
        self.cfg['big_icon'] = 72
        for step in (16,24,32,48,64,96):
            self.cfg['grid'] = step
            self.layout.store_position(self.cfg,f,-1516,-80)
            self.assertEqual(self.layout.position(self.cfg,f),(-1516,-80))
        w,h = self.layout.metrics(self.cfg,f,self.left)[3:]
        self.assertLessEqual(w,1560)
        self.assertLessEqual(h,860)

    def test_dimensions(self):
        f = dict(col=0,row=0,cols=3,rows=3)
        self.cfg.update(folders=[f],memo=dict(x=500,y=20,items=[{}]*20))
        with patch.object(self.layout,'screen',return_value=self.area):
            self.assertEqual(self.layout.main_boxes(self.cfg),[(20,20,196,196),(500,20,428,342)])
            f.update(show_names=True,show_title=True,compact=False,cols=9)
            self.assertEqual(self.layout.main_boxes(self.cfg)[0][2:],(196,196))
            self.assertEqual(self.layout.main_boxes(self.cfg)[1][3],358)

    def test_tile_migration(self):
        self.cfg.update(memo=dict(x=1472,y=20),folders=[])
        for x,y in [(1602,368),(1326,20),(1456,368),(1748,368)]:
            f = {}
            self.layout.store_position(self.cfg,f,x,y)
            self.cfg['folders'].append(f)
        with patch.object(self.layout,'screen',return_value=self.area):
            self.assertTrue(self.layout.migrate_tiles(self.cfg,[]))
            self.assertFalse(self.layout.migrate_tiles(self.cfg,[]))
            boxes=self.layout.main_boxes(self.cfg)
            self.assertEqual([r[0] for r in boxes],[1502,1270,1300,1704,1472])
            for i,box in enumerate(boxes):
                self.assertTrue(self.layout.clear(*box,boxes[:i]+boxes[i+1:]))

    def test_preview_clicks(self):
        from folderpopup import preview_rects
        full = list(preview_rects(196,196,9))
        self.assertEqual([(r.y(),r.x()) for r in full],
                         [(y,x) for y in (20,76,132) for x in (20,76,132)])
        for n in range(19):
            rects = list(preview_rects(196,196,n))
            self.assertEqual(rects,full[:n])
            self.assertEqual(len(rects),min(n,9))
            for rect in rects:
                self.assertFalse(any(rect.intersects(other) for other in rects if other != rect))
                self.assertGreater(rect.left(),10)
                self.assertLess(rect.right(),185)

    def test_inactive_widgets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory,'music'+'widget.json')
            self.store.write_json(path,dict(x=20,y=20,width=428,height=640,hwnd=0,pid=1))
            self.assertIsNone(self.layout.widget_box(directory,'music'))

    def test_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory)/'config.json')
            self.store.write_json(path,dict(folders=[],grid=48))
            self.store.write_json(path,dict(folders=[],grid=32))
            original = os.replace
            def fail(src,dst):
                if dst == path:
                    raise PermissionError
                original(src,dst)
            with patch('os.replace',side_effect=fail):
                with self.assertRaises(PermissionError):
                    self.store.write_json(path,dict(folders=[],grid=96))
            self.assertEqual(self.store.read_json(path)['grid'],32)
            Path(path).write_text('{',encoding='utf8')
            self.assertEqual(self.store.read_json(path)['grid'],32)
            Path(path+'.bak').write_text('{',encoding='utf8')
            with self.assertRaises(ValueError):
                self.store.write_json(path,dict(folders=[]))


if __name__ == '__main__':
    unittest.main()
