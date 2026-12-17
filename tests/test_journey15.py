"""Headless Eifel map actions. No desktop, game, input or personal files."""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import numpy as np
from scipy.spatial import cKDTree

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
import journey as j


def path(end=(100.,200.), **kwargs):
    values=dict(arrives=True,limited=False,length=840.,destination=end,junctions=[])
    return NS(**dict(values,**kwargs))


class MapTest(unittest.TestCase):
    def setUp(self):
        self.m=m=j.Map.__new__(j.Map)
        m.app=NS(solo_mode=True)
        self.source=dict(key='11',name='Town',point=(110.,205.),stamp='a')
        state=dict(frame=dict(x=0.,y=3.,z=0.,yaw=0.),native=self.source)
        m.s=NS(state=state,eifel=True,car=object(),set_target=Mock())
        m.road_tree=cKDTree([(100.,200.),(125.,260.)])
        m.lines=[1]
        m.scale=1.
        m.center=np.array([100.,200.])
        m.canvas=Mock()
        m.canvas.winfo_width.return_value=540
        m.canvas.winfo_height.return_value=420
        m.canvas.bbox.return_value=(210,350,500,375)
        m.job=m.entry=m.native=m.start=m.end=m.path=m.alternative=m.original=None
        m.requested=m.anchor=m.render=m.cursor=m.dialog=None
        m.handpicked=m.closed=False
        m.pool=Mock()
        m.pool.submit.side_effect=lambda *args,**kwargs:Mock()
        m.note,m.summary,m.confirm,m.win=Mock(),Mock(),Mock(),Mock()
        m.schedule=Mock()
        self.entry=self.enterContext(patch.object(j,'entry_pose',return_value=None))

    def test_parse_two_signed_numbers_and_spaced_separator(self):
        for raw in ('125.50 - 275.25','125.50 275.25','125.50, 275.25',
                    ' 125.50，275.25 ', '125.50 — 275.25'):
            self.assertEqual(j.parse_coordinates(raw),(125.50,275.25))
        self.assertEqual(j.parse_coordinates('-1.25 - -2.5'),(-1.25,-2.5))
        self.assertEqual(j.parse_coordinates('4 -2'),(4.,-2.))
        for raw in ('','0','1,2,3','1e50, 2','nan, 3','1,+inf','1.2.3 4','2,- 4',None):
            with self.assertRaises(ValueError):
                j.parse_coordinates(raw)

    def test_click_and_control_click_are_ordinary_road_previews(self):
        m=self.m
        for state in (0,4):
            m.choose(NS(state=state,x=270,y=210))
            self.assertEqual(m.requested,(100.,200.))
            self.assertEqual(m.pool.submit.call_args.args[2],(100.,200.))
            m.job=None
            m.display_manual((path(),None,''))
            m.s.set_target.assert_not_called()
        m.commit()
        m.s.set_target.assert_called_once_with((100.,200.))
        self.assertEqual(self.source['point'],(110.,205.))

    def test_hover_uses_world_axes_and_measures_beyond_snap_radius(self):
        m=self.m
        m.hover(NS(x=267,y=206))
        label=m.canvas.create_text.call_args.kwargs['text']
        for expected in ('103.00','204.00','5.0 米'):
            self.assertIn(expected,label)
        m.hover(NS(x=470,y=210))
        self.assertIn('200.0 米',m.canvas.create_text.call_args.kwargs['text'])
        m.unhover()
        self.assertIsNone(m.cursor)
        m.pool.submit.assert_not_called()

    def test_far_click_cancels_old_work_and_prevents_accidental_commit(self):
        m=self.m
        m.select_point((100.,200.))
        stale=m.job
        m.select_point((-100.,200.))
        stale.cancel.assert_called_once()
        self.assertIsNone(m.job)
        self.assertIsNone(m.path)
        self.assertIn('200.0 米',m.summary.config.call_args.kwargs['text'])
        m.commit()
        m.s.set_target.assert_not_called()

    def test_road_offset_measured_to_actual_endpoint(self):
        m=self.m
        m.select_point((80.,200.),focus=True)
        self.assertEqual(m.anchor,(100.,200.))
        m.job=None
        m.display_manual((path((105.,200.)),None,''))
        self.assertIn('25.0 米',m.summary.config.call_args.kwargs['text'])
        self.assertEqual(m.original,(80.,200.))
        m.s.set_target.assert_not_called()
        m.commit()
        m.s.set_target.assert_called_once_with((105.,200.))

    def test_unexpected_endpoint_change_is_never_silent(self):
        m=self.m
        m.select_point((100.,200.))
        m.job=None
        m.display_manual((path((125.,260.)),None,''))
        m.commit()
        self.assertIsNone(m.path)
        m.s.set_target.assert_not_called()

    def test_alternative_is_separate_and_requires_two_actions(self):
        m=self.m
        m.select_point((80.,200.))
        m.job=None
        alt=NS(path=path((125.,260.)),gap_m=65.)
        m.display_manual((None,alt,'不可达'))
        self.assertIn('75.0 米',m.summary.config.call_args.kwargs['text'])
        m.commit()
        self.assertIn('75.0 米',m.note.set.call_args.args[0])
        m.s.set_target.assert_not_called()
        m.commit()
        m.s.set_target.assert_called_once_with((125.,260.))

    def test_native_can_be_restored_only_from_live_snapshot(self):
        m=self.m
        m.sync_native(m.actual())
        first=m.job
        m.select_point((100.,200.))
        first.cancel.assert_called_once()
        manual=m.job
        self.assertTrue(m.handpicked)
        m.s.state['native']=dict(key='12',name='New',point=(125.,260.),stamp='b')
        m.restore_native()
        manual.cancel.assert_called_once()
        self.assertEqual(m.native['key'],'12')
        self.assertFalse(m.handpicked)
        self.assertEqual(m.job_kind,'native')
        self.assertEqual(m.pool.submit.call_args.args[2],(125.,260.))
        m.job=None
        m.path=path((125.,260.))
        m.end=m.path.destination
        m.s.state['native']=None
        m.commit()
        m.s.set_target.assert_not_called()
        m.select_point((100.,200.))
        manual=m.job
        m.restore_native()
        self.assertIs(m.job,manual)

    def test_offroad_only_submits_destination_not_an_entry_or_command(self):
        m=self.m
        self.entry.return_value=(11.,3.,22.,1.)
        m.select_point((100.,200.))
        self.assertEqual(m.pool.submit.call_args.args[-1],self.entry.return_value)
        m.job=None
        m.display_manual((path(),None,''))
        m.s.set_target.assert_not_called()
        m.commit()
        m.s.set_target.assert_called_once_with((100.,200.))
        self.assertIn('手动',m.note.set.call_args.args[0])
        self.assertIn('Ctrl + F7',m.note.set.call_args.args[0])

    def test_close_does_not_send_destination(self):
        self.m.close()
        self.m.close()
        self.m.win.destroy.assert_called_once()
        self.m.pool.shutdown.assert_called_once_with(wait=False,cancel_futures=True)
        self.m.s.set_target.assert_not_called()

    def test_parking_exit_prefix_not_offered_as_a_drive_route(self):
        m=self.m
        with self.assertRaisesRegex(ValueError,'手动'):
            m.display_route(path(turnout=True))
        m.alternative=NS(path=path(turnout=True))
        m.commit()
        m.alternative=None
        m.path=path(turnout=True)
        m.end=m.path.destination
        m.commit()
        m.s.set_target.assert_not_called()

    def test_coordinate_dialog_enter_and_escape_are_preview_only(self):
        m=self.m
        with patch.object(j,'tk') as tk:
            d=tk.Toplevel.return_value
            m.coordinates()
            callbacks={args[0]:args[1] for args,kwargs in d.bind.call_args_list}
            tk.Entry.return_value.get.return_value='-100,200'
            self.assertEqual(callbacks['<Return>'](),'break')
            self.assertIs(m.dialog,d)
            m.pool.submit.assert_not_called()
            tk.Entry.return_value.get.return_value='99 - 200'
            self.assertEqual(callbacks['<Return>'](),'break')
            self.assertIsNone(m.dialog)
            self.assertEqual(m.requested,(99.,200.))
            m.coordinates()
            self.assertEqual(d.bind.call_args.args[1](),'break')
            self.assertIsNone(m.dialog)
        m.s.set_target.assert_not_called()

    def test_window_binds_control_click_and_escape_without_real_desktop(self):
        app=NS(root=object(),solo_mode=True,session=NS(cruise_limit=65))
        with patch.object(j,'tk') as tk,patch.object(j,'ttk'),patch.object(j,'ThreadPoolExecutor'), \
                patch.object(j.Map,'load'),patch.object(j.Map,'update'):
            w=tk.Toplevel.return_value
            w.winfo_screenwidth.return_value=1000
            w.winfo_screenheight.return_value=700
            tk.IntVar.return_value.get.return_value=65
            m=j.Map(app)
            w.minsize.assert_called_once_with(850,530)
            keys={args[0]:args[1] for args,kw in m.canvas.bind.call_args_list}
            self.assertEqual(keys['<Button-1>'],keys['<Control-Button-1>'])
            self.assertEqual(keys['<Motion>'],m.hover)
            self.assertEqual(w.bind.call_args.args[0],'<Escape>')
            w.bind.call_args.args[1](None)
            self.assertTrue(m.closed)
            w.destroy.assert_called_once()


if __name__=='__main__':
    unittest.main()
