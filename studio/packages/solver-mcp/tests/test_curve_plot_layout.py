"""Rendered export bounds: long labels must survive without hiding legends."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import matplotlib
matplotlib.use('Agg')
from matplotlib.figure import Figure
import numpy as np

from tianix_solver_mcp.curve_plot import plot_result_curve


class CurveExportBoundsTests(unittest.TestCase):
    def _plot_and_measure(self, *, outside_legend):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'results').mkdir()
            t=np.linspace(0,1,121)
            rows=['time,normal_contact_force_on_Block_N,downslope_contact_force_on_Block_N']
            rows.extend(f'{x},{.9+.08*np.cos(23*x)},{.5+.45*np.sin(19*x)}' for x in t)
            (root/'results/history.csv').write_text('\n'.join(rows),encoding='utf-8')
            args=dict(source='history.csv',x='time',filename='layout.png',locale='en-US',
                y=['normal_contact_force_on_Block_N','downslope_contact_force_on_Block_N'] if outside_legend else ['normal_contact_force_on_Block_N'],
                y_label='Contact force on Block (N) — '+('measured normal and tangential load '*3),
                x_label='Physical time (s) — '+('actual saved source samples '*5),
                title='Saved reaction history — '+('original specimen and physical units '*3))
            captured={}
            original=Figure.savefig

            def measure(figure,*save_args,**save_kwargs):
                figure.canvas.draw()
                renderer=figure.canvas.get_renderer()
                # Independently compare full rendered text extents to the
                # bounds actually requested for export, including its padding.
                export=figure.get_tightbbox(renderer,bbox_extra_artists=save_kwargs.get('bbox_extra_artists'))
                export=export.transformed(figure.dpi_scale_trans).padded(save_kwargs.get('pad_inches',.1)*figure.dpi)
                axis=figure.axes[0]
                artists=[axis.xaxis.label,axis.yaxis.label,*figure.texts]
                if axis.get_legend() is not None:artists.append(axis.get_legend())
                captured['bounds']=export.extents.copy()
                captured['artists']=[(artist.get_text() if hasattr(artist,'get_text') else 'legend',
                    artist.get_window_extent(renderer).extents.copy()) for artist in artists]
                captured['fonts']=[axis.xaxis.label.get_fontsize(),axis.yaxis.label.get_fontsize()]
                captured['weights']=[axis.xaxis.label.get_fontweight(),axis.yaxis.label.get_fontweight()]
                return original(figure,*save_args,**save_kwargs)

            with patch.object(Figure,'savefig',measure):
                result=plot_result_curve(root,args)
            self.assertEqual(result['legend_placement'],'outside' if outside_legend else 'none')
            self.assertEqual(captured['fonts'],[36,36])
            self.assertEqual(captured['weights'],['bold','bold'])
            bounds=captured['bounds']
            for name,box in captured['artists']:
                with self.subTest(artist=name):
                    self.assertGreaterEqual(box[0],bounds[0],name)
                    self.assertGreaterEqual(box[1],bounds[1],name)
                    self.assertLessEqual(box[2],bounds[2],name)
                    self.assertLessEqual(box[3],bounds[3],name)
            self.assertTrue((root/'reports/layout.png').is_file())

    def test_long_axis_labels_and_caption_are_inside_saved_bounds(self):
        self._plot_and_measure(outside_legend=False)

    def test_long_labels_keep_outside_legend_inside_saved_bounds(self):
        self._plot_and_measure(outside_legend=True)


if __name__=='__main__':
    unittest.main()
