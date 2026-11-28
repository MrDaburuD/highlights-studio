import unittest
from fractions import Fraction

import helpers  # noqa: F401
import make_resolve_project as mrp


class TimebaseTests(unittest.TestCase):
    def test_integer_fps(self):
        tb = mrp.Timebase(Fraction(60))
        self.assertEqual(tb.frame_duration(), "1/60s")
        self.assertEqual(tb.t(90), "90/60s")
        self.assertEqual(tb.frames(1.5), 90)

    def test_ntsc_fps(self):
        tb = mrp.Timebase(Fraction(60000, 1001))
        self.assertEqual(tb.frame_duration(), "1001/60000s")
        self.assertEqual(tb.t(2), "2002/60000s")
        self.assertEqual(tb.frames(1.0), 60)

    def test_clock_formats(self):
        self.assertEqual(mrp.clock(3725), "1:02:05")


class GeometryTests(unittest.TestCase):
    def test_full_frame_clip_has_identity_scale_and_zero_position(self):
        scale, x, y = mrp.place_clip(1920, 1080, 1920, 1080, 1920, 960, 540)
        self.assertEqual((scale, x, y), (1.0, 0.0, 0.0))

    def test_position_units_are_percent_of_height(self):
        # сдвиг вверх на 108 px при высоте 1080 это +10 единиц
        _, _, y = mrp.place_clip(1920, 1080, 1920, 1080, 1920, 960, 540 - 108)
        self.assertEqual(y, 10.0)

    def test_pip_in_bottom_right_corner(self):
        class Args:
            pip_width, pip_margin, pip_corner = 420, 40, "br"

        scale, x, y = mrp.pip_geometry(
            Args, 1920, 1080, {"width": 1920, "height": 1080})

        self.assertAlmostEqual(scale, 420 / 1920, places=3)
        self.assertGreater(x, 0)   # правее центра
        self.assertLess(y, 0)      # ниже центра

    def test_watermark_sits_above_bottom_camera(self):
        class Args:
            pip_width, pip_margin, pip_corner = 420, 40, "br"

        cam = {"width": 1920, "height": 1080}
        _, _, cam_y = mrp.pip_geometry(Args, 1920, 1080, cam)
        _, _, mark_y = mrp.watermark_next_to_pip(Args, 1920, 1080, cam)
        self.assertGreater(mark_y, cam_y)  # выше камеры (y растёт вверх)

    def test_watermark_below_top_camera(self):
        class Args:
            pip_width, pip_margin, pip_corner = 420, 40, "tr"

        cam = {"width": 1920, "height": 1080}
        _, _, cam_y = mrp.pip_geometry(Args, 1920, 1080, cam)
        _, _, mark_y = mrp.watermark_next_to_pip(Args, 1920, 1080, cam)
        self.assertLess(mark_y, cam_y)

    def test_vertical_watermark_is_in_cam_zone(self):
        class Args:
            top_h = 1264

        _, _, y = mrp.watermark_in_vertical(Args)
        self.assertLess(y, 0)  # ниже центра кадра, то есть в нижней зоне


class DrawtextEscapeTests(unittest.TestCase):
    def test_special_characters(self):
        self.assertEqual(mrp.escape_drawtext("a:b"), "a\\:b")
        self.assertEqual(mrp.escape_drawtext("it's"), "it\\'s")
        self.assertEqual(mrp.escape_drawtext("100%"), "100\\%")


class SafeNameTests(unittest.TestCase):
    def test_file_name(self):
        self.assertEqual(mrp.safe_file_name("TT 01 candidate_1"), "TT_01_candidate_1")
        self.assertEqual(mrp.safe_file_name("Хайлайты — авто"), "Хайлайты___авто")


if __name__ == "__main__":
    unittest.main()
