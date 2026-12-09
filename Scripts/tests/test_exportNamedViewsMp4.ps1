$ErrorActionPreference = 'Stop'
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $testCode = @'
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from PIL import Image

project = Path.cwd()
spec = importlib.util.spec_from_file_location('named_mp4', project / 'exportNamedViewsMp4.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class TimeTableTests(unittest.TestCase):
    def test_irregular_timings_and_last_hold(self):
        values = module.frame_durations([0.0, .037, .100, .251], .270, .062, .500)
        self.assertEqual(values, [.037, .063, .151, .581])
        self.assertAlmostEqual(sum(values), .832)

    def test_millisecond_rounding_does_not_accumulate(self):
        stamps = [i / 60 for i in range(600)]
        values = module.frame_durations(stamps, stamps[-1], 1 / 60)
        self.assertAlmostEqual(sum(values), 10.0)
        self.assertTrue(all(d > 0 for d in values))

    def test_invalid_timings(self):
        for stamps, end, tail, hold in [([], 1, .1, 0), ([.1], 1, .1, 0),
                                        ([0, .2, .1], 1, .1, 0),
                                        ([0, .5], .4, .1, 0),
                                        ([0], 1, 0, 0), ([0], 1, .1, -1),
                                        ([0, float('nan')], 1, .1, 0)]:
            with self.subTest(stamps=stamps), self.assertRaises(ValueError):
                module.frame_durations(stamps, end, tail, hold)

    def test_concat_only_references_generated_relative_paths(self):
        text = module.concat_text([.01, .04])
        self.assertEqual(text.count('duration '), 2)
        self.assertEqual(text.count("file 'frames/frame_000001.png'"), 2)
        self.assertIn('option framerate 1000', text)
        with self.assertRaises(ValueError):
            module.concat_text([float('nan')])


class IntegerIndexArray:
    """复现 .NET 数组：支持遍历及整数索引，不支持 Python slice。"""
    def __init__(self, values):
        self.values = tuple(values)
    def __len__(self):
        return len(self.values)
    def __getitem__(self, index):
        if isinstance(index, slice):
            raise TypeError('array index has type slice, expected an integer')
        return self.values[index]


class DotNetArrayTests(unittest.TestCase):
    def settings_from_native_array(self, uniform):
        calls = []
        def list_box(items, *args):
            calls.append(items)
            return items[1] if len(calls) == 2 and uniform else items[0]
        values = ['120', '10', '0'] + (['60'] if uniform else [])
        fake_rs = types.SimpleNamespace(ListBox=list_box,
                    PropertyListBox=lambda *args: IntegerIndexArray(values))
        fake_sc = types.SimpleNamespace(sticky={})
        with patch.object(module, 'rs', fake_rs, create=True), patch.object(module, 'sc', fake_sc, create=True):
            return module.choose_settings()

    def test_property_dialog_native_array_measured_timing(self):
        settings = self.settings_from_native_array(False)
        self.assertEqual(settings['frames'], 120)
        self.assertEqual(settings['delay_ms'], 10)
        self.assertEqual(settings['timing'], 'Measured')

    def test_property_dialog_native_array_fixed_fps(self):
        settings = self.settings_from_native_array(True)
        self.assertEqual(settings['fps'], 60)
        self.assertEqual(settings['timing'], 'Uniform')

    def test_frustum_native_array(self):
        point = types.SimpleNamespace(X=1., Y=2., Z=3.)
        projection = types.SimpleNamespace(GetFrustum=lambda: IntegerIndexArray(
                    [True, -2., 2., -1., 1., .1, 1000.]), IsValidCamera=True,
                    IsValidFrustum=True, CameraLocation=point, CameraDirection=point,
                    CameraUp=point, IsPerspectiveProjection=True,
                    IsTwoPointPerspectiveProjection=False)
        state = module.ViewState.__new__(module.ViewState)
        state.projection = projection
        state.target = point
        state.cplane = types.SimpleNamespace(Plane=types.SimpleNamespace(Origin=point, XAxis=point, YAxis=point),
                    GridSpacing=1., SnapSpacing=1., GridLineCount=70, ThickLineFrequency=5, DepthBuffered=False)
        state.mode = types.SimpleNamespace(Id='display-mode')
        state.grid = state.grid_axes = state.world_axes = True
        state.clips = []
        self.assertEqual(state.describe()['frustum'], [-2., 2., -1., 1., .1, 1000.])


class Event:
    def __init__(self):
        self.handlers = []
    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self
    def __isub__(self, handler):
        self.handlers.remove(handler)
        return self


class FakeClock:
    def __init__(self):
        self.Elapsed = types.SimpleNamespace(TotalSeconds=0)
    def Start(self):
        pass
    def Stop(self):
        pass


class FakeState:
    def __init__(self, doc, viewport, clips):
        self.signature = str(viewport.value)
        self.disposed = False
    def dispose(self):
        self.disposed = True


class SamplerTests(unittest.TestCase):
    def setUp(self):
        self.event = Event()
        self.pipeline = types.SimpleNamespace(DrawForeground=self.event)
        self.viewport = types.SimpleNamespace(Id=7, value=0)
        self.view = types.SimpleNamespace(MainViewport=self.viewport,
                    ClientRectangle=types.SimpleNamespace(Width=640, Height=480),
                    RealtimeDisplayMode=None)
        self.doc = types.SimpleNamespace(RuntimeSerialNumber=9)
        self.settings = dict(mode='ConstantTime', frames=5, delay_ms=10,
                             timing='Measured', hold=0, fps=30)
        self.patches = [patch.object(module, 'Rhino', types.SimpleNamespace(Display=types.SimpleNamespace(DisplayPipeline=self.pipeline)), create=True),
                        patch.object(module, 'System', types.SimpleNamespace(Diagnostics=types.SimpleNamespace(Stopwatch=FakeClock)), create=True),
                        patch.object(module, 'ViewState', FakeState),
                        patch.object(module, 'cancelled', lambda: None)]
        for p in self.patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.sampler = module.NativeSampler(self.doc, self.view, [], (640, 480))

    def draw(self, value, view_id=7, capture=False):
        # MainViewport 故意不变；管线视口携带本帧的临时投影。
        event_view = types.SimpleNamespace(Id=view_id, value=value)
        event = types.SimpleNamespace(Viewport=event_view, RhinoDoc=self.doc,
                Display=types.SimpleNamespace(NestLevel=0, IsInViewCapture=capture, IsPrinting=False))
        self.sampler.clock.Elapsed.TotalSeconds += .01
        for handler in list(self.event.handlers):
            handler(None, event)

    def test_captures_pipeline_camera_and_unsubscribes(self):
        def restore(*args):
            self.draw(99, view_id=999)
            self.draw(99, capture=True)
            for value in range(1, 6):
                self.draw(value)
            self.viewport.value = 5
            return True
        self.doc.NamedViews = types.SimpleNamespace(RestoreAnimatedConstantTime=restore)
        durations = self.sampler.collect(0, self.settings)
        self.assertEqual([state.signature for _, state in self.sampler.samples], list('012345'))
        self.assertEqual(len(durations), 6)
        self.assertEqual(self.sampler.raw_draw_count, 5)
        self.assertEqual(self.event.handlers, [])
        self.sampler.dispose()
        self.assertTrue(all(state.disposed for _, state in self.sampler.samples))

    def test_unsubscribes_when_native_api_raises(self):
        def restore(*args):
            raise RuntimeError('native failure')
        self.doc.NamedViews = types.SimpleNamespace(RestoreAnimatedConstantTime=restore)
        with self.assertRaisesRegex(RuntimeError, 'native failure'):
            self.sampler.collect(0, self.settings)
        self.assertEqual(self.event.handlers, [])

    def test_rejects_missing_intermediate_frames(self):
        def restore(*args):
            self.viewport.value = 5
            return True
        self.doc.NamedViews = types.SimpleNamespace(RestoreAnimatedConstantTime=restore)
        with self.assertRaisesRegex(RuntimeError, '中间帧'):
            self.sampler.collect(0, self.settings)
        self.assertEqual(self.event.handlers, [])

    def test_event_errors_are_reported_after_unsubscribing(self):
        def restore(*args):
            self.view.ClientRectangle.Width = 800
            self.draw(1)
            return True
        self.doc.NamedViews = types.SimpleNamespace(RestoreAnimatedConstantTime=restore)
        with self.assertRaisesRegex(RuntimeError, '尺寸改变'):
            self.sampler.collect(0, self.settings)
        self.assertEqual(self.event.handlers, [])

    def test_final_projection_can_change_without_another_draw(self):
        def restore(*args):
            for value in range(1, 5):
                self.draw(value)
            self.viewport.value = 5
            return True
        self.doc.NamedViews = types.SimpleNamespace(RestoreAnimatedConstantTime=restore)
        durations = self.sampler.collect(0, self.settings)
        self.assertEqual(self.sampler.samples[-1][1].signature, '5')
        self.assertEqual(len(durations), 6)
        self.assertTrue(all(d > 0 for d in durations))


class EncodingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = module.find_ffmpeg()
        if not cls.ffmpeg:
            raise RuntimeError('A real FFmpeg executable is required for integration tests')

    def run_encoding(self, size, lossless):
        # 自动清理由 tempfile 创建的专用测试目录，不触及用户输出。
        with tempfile.TemporaryDirectory(prefix='镜头测试 空格_', dir=project / '.tools') as directory:
            root = Path(directory)
            (root / 'frames').mkdir()
            originals = []
            for index in range(4):
                image = Image.new('RGB', size)
                image.putdata([((x * 11 + index * 40) % 256, (y * 7) % 256,
                                (x * 5 + y * 3 + index * 20) % 256)
                               for y in range(size[1]) for x in range(size[0])])
                originals.append(image.tobytes())
                image.save(root / 'frames' / ('frame_%06d.png' % index))
            durations = [.037, .063, .151, .081]
            fake_rhino = types.SimpleNamespace(RhinoApp=types.SimpleNamespace(Wait=lambda: None))
            with patch.object(module, 'Rhino', fake_rhino, create=True), patch.object(module, 'cancelled', lambda: None):
                movie = Path(module.encode(self.ffmpeg, directory, durations, lossless))
            self.assertEqual(movie.name, 'animation.mp4')
            self.assertFalse((root / 'animation.partial.mp4').exists())
            self.assertTrue((root / 'ffmpeg.log').exists())
            decoded = subprocess.run([self.ffmpeg, '-hide_banner', '-i', str(movie),
                    '-vf', 'showinfo', '-fps_mode', 'passthrough', '-f', 'rawvideo',
                    '-pix_fmt', 'rgb24', 'pipe:1'], capture_output=True)
            self.assertEqual(decoded.returncode, 0, decoded.stderr.decode('utf-8', 'replace'))
            log = decoded.stderr.decode('utf-8', 'replace')
            pts = [float(value) for value in re.findall(r'\bn:\s*\d+.*?pts_time:([\d.]+)', log)]
            # 所有原始 PNG + 1 个表达末帧停留的副本；总时长误差至多 1ms。
            self.assertEqual(len(pts), 5, log)
            for actual, expected in zip(pts, [0, .037, .100, .251, .332]):
                self.assertAlmostEqual(actual, expected, places=3)
            if lossless:
                self.assertEqual(decoded.stdout, b''.join(originals + originals[-1:]), 'lossless RGB pixels differ')
            else:
                even_width, even_height = size[0] + size[0] % 2, size[1] + size[1] % 2
                self.assertEqual(len(decoded.stdout), even_width * even_height * 3 * 5)
            match = re.search(r'Duration: (\d+):(\d+):([\d.]+)', log)
            duration = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
            self.assertLessEqual(abs(duration - sum(durations)), .011, log)

    def test_compatible_mp4_odd_size_and_unicode_path(self):
        self.run_encoding((65, 49), False)

    def test_lossless_rgb_keeps_all_pixels_and_odd_size(self):
        self.run_encoding((65, 49), True)

    def test_cancelling_encoding_stops_child_process(self):
        from unittest.mock import Mock
        process = Mock()
        process.poll.return_value = None
        fake_rhino = types.SimpleNamespace(RhinoApp=types.SimpleNamespace(Wait=lambda: None))
        with tempfile.TemporaryDirectory(prefix='encode_cancel_', dir=project / '.tools') as directory:
            with patch.object(module.subprocess, 'Popen', return_value=process), \
                 patch.object(module, 'Rhino', fake_rhino, create=True), \
                 patch.object(module, 'cancelled', side_effect=module.ExportCancelled('cancel')):
                with self.assertRaises(module.ExportCancelled):
                    module.encode(self.ffmpeg, directory, [.1], False)
            process.terminate.assert_called_once()
            process.wait.assert_called_once_with(timeout=5)
            self.assertFalse((Path(directory) / 'animation.mp4').exists())


unittest.main(verbosity=2)
'@
    python -c $testCode
    if ($LASTEXITCODE -ne 0) { throw 'Named Views MP4 verification failed.' }
}
finally { Pop-Location }
