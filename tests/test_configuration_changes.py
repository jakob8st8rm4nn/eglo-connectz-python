"""Local immutable edits, shared temperature scale and protocol-specific rounding."""
import itertools
import unittest
from awox import (ScheduleWritePart, PresenceWritePart, routine_white_settings,
                  routine_color_settings, routine_hs_settings, power_cut_white_scene,
                  power_cut_hs_scene, power_cut_color_scene, decode_light_settings,
                  mired_from_percent, percent_from_mired)
from awox.lighting import percentage_to_value


class ConfigurationChanges(unittest.TestCase):
    def test_temperature_formats_and_range(self):
        for p in range(101):
            value = mired_from_percent(p)
            self.assertEqual(value, percentage_to_value(p, 153, 454))
            self.assertEqual(percent_from_mired(value), p)
        bounds = (2700, 6500)
        for p, expected in ((0,154),(50,262),(100,370)):
            self.assertEqual(mired_from_percent(p, temperature_range_kelvin=bounds), expected)
            self.assertEqual(percent_from_mired(expected, temperature_range_kelvin=bounds), p)
        for kw in ({'temperature_kelvin':2700}, {'temperature_mired':370},
                   {'temperature_percent':100, 'temperature_range_kelvin':bounds}):
            self.assertEqual(routine_white_settings(50, power_on=True, **kw), b'\x01\x32\x72\x01')
            self.assertEqual(power_cut_white_scene(50, **kw), b'\x01\x32\x72\x01')
        for bounds in ((6500,2700),(2700,2700),(2000,6500),(2700,2701),(True,6500)):
            with self.assertRaises(ValueError):
                mired_from_percent(50, temperature_range_kelvin=bounds)

    def test_temperature_percent_validation_messages(self):
        part = ScheduleWritePart.timer(20, bytes(4), enabled=False)
        for value in (-1, 101, True, 50.0, None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, r"^percent must be 0\.\.100$"):
                    mired_from_percent(value)
                for encode in (
                    lambda: routine_white_settings(50, value, power_on=True),
                    lambda: power_cut_white_scene(50, value),
                    lambda: part.with_changes(temperature_percent=value),
                ):
                    with self.assertRaisesRegex(ValueError, r"^temperature_percent must be an integer in 0\.\.100$"):
                        encode()

    def test_all_flag_combinations_preserve_unedited_bits(self):
        for flags in range(256):
            for cls, offset, raw in (
                (ScheduleWritePart,5,bytes((3,1,0,0xff,0xff,flags,30,0x72,1,0xab))),
                (PresenceWritePart,2,bytes((1,0xff,flags,30,0x72,1))+bytes(6)+b'\xff\xab'),
            ):
                part=cls(raw)
                self.assertEqual(part.with_changes(),part)
                self.assertEqual(part.with_changes(brightness_percent=50).settings,raw[:offset+1]+b'\x32'+raw[offset+2:])
                self.assertEqual(part.with_changes(brightness_percent=None).settings[offset+1],255)
                new=part.with_changes(power_on=False,candle_enabled=True,temperature_mired=370)
                self.assertEqual(new.settings[offset], (flags & ~0x17)|0x10)
                self.assertEqual(new.settings[offset+1:offset+4],b'\x1e\x72\x01')
                self.assertEqual(new.settings[:offset]+new.settings[offset+4:],raw[:offset]+raw[offset+4:])
                new=part.with_changes(hs=(120,100))
                self.assertEqual(new.settings[offset:offset+4],bytes(((flags & ~6)|2,30,85,254)))
                self.assertEqual(part.settings,raw)

    def test_batch_schedule_and_presence_changes(self):
        timer=ScheduleWritePart.timer(20,b'\x21\x1e\x72\x01',enabled=False)
        new=timer.with_changes(enabled=True,duration_minutes=40,brightness_percent=50,transition_minutes=10)
        self.assertEqual(new.settings,bytes.fromhex('82 00 28 00 0a 21 32 72 01 00'))
        part=PresenceWritePart.create(bytes(4),enabled=False,weekdays_mask=62,repeat=True)
        new=part.with_changes(enabled=True,repeat=False,slot_changes={0:True,47:True},random_enabled=True)
        self.assertEqual(new.settings[1],62)
        self.assertEqual(new.settings[6:13],b'\x01\x00\x00\x00\x00\x80\x01')
        self.assertEqual(new.with_changes(weekdays_mask=1,repeat=True).settings[1],129)
        self.assertEqual(new.with_changes(slot_changes={0:False}).settings[11],128)

    def test_conflicts_and_invalid_inputs(self):
        part=ScheduleWritePart.timer(20,bytes(4),enabled=False)
        for kw in ({'temperature_kelvin':2700,'temperature_mired':370},
                   {'rgb':(255,0,0),'hs':(0,100)}, {'rgb':(1,2,3),'temperature_percent':30},
                   {'temperature_range_kelvin':(2700,6500)}, {'light_fields':bytes(4),'brightness_percent':30},
                   {'hs':(361,50)}, {'hs':(180,101)}, {'hs':(0,100,1)}, {'hs':(float('nan'),0)},
                   {'temperature_percent':101}, {'temperature_mired':None}, {'clock_time':(12,0)},
                   {'brightness_percent':101}):
            with self.subTest(kw=kw),self.assertRaises((ValueError,TypeError)):
                part.with_changes(**kw)
        self.assertEqual(part.settings,ScheduleWritePart.timer(20,bytes(4),enabled=False).settings)

    def test_color_rounding_and_decoding(self):
        self.assertEqual(routine_hs_settings(50,120,100,power_on=True),routine_color_settings(50,0,255,0,power_on=True))
        self.assertEqual(power_cut_hs_scene(50,120,100),power_cut_color_scene(50,0,255,0))
        self.assertEqual(routine_hs_settings(50,120,100,power_on=True)[2],85)
        self.assertEqual(power_cut_hs_scene(50,120,100)[2],84)
        settings=decode_light_settings(routine_white_settings(50,temperature_mired=370,power_on=True))
        self.assertEqual((settings.temperature_kelvin,settings.temperature_percent,settings.hs,settings.rgb),(2703,72,None,None))
        settings=decode_light_settings(routine_hs_settings(50,0,100,power_on=True))
        self.assertEqual((settings.hs,settings.rgb,settings.temperature_kelvin),((0.,100.),(255,0,0),None))

    def test_scale_aware_decoded_light_and_status(self):
        from awox.status import LampStatus
        from dataclasses import replace
        status = LampStatus(1, b'', None, 1, True, 80, None, 370, 0x80, 0.)
        bounds = (2700, 6500)
        for mired in range(153, 455):
            settings = decode_light_settings(b'\x01\x32' + mired.to_bytes(2, 'little'))
            state = replace(status, white_temperature_mired=mired)
            self.assertEqual(settings.get_temperature_percent(), settings.temperature_percent)
            self.assertEqual(state.get_color_temperature_percent(), state.color_temperature_percent)
            expected = percent_from_mired(mired, temperature_range_kelvin=bounds)
            self.assertEqual(settings.get_temperature_percent(temperature_range_kelvin=bounds), expected)
            self.assertEqual(state.get_color_temperature_percent(temperature_range_kelvin=bounds), expected)
        for p in range(101):
            mired = mired_from_percent(p, temperature_range_kelvin=bounds)
            settings = decode_light_settings(b'\x01\x32' + mired.to_bytes(2, 'little'))
            self.assertEqual(settings.get_temperature_percent(temperature_range_kelvin=bounds), p)
        for raw in (bytes.fromhex('03 32 54 fe'), bytes.fromhex('01 32 ff ff'), bytes.fromhex('05 32 01 00')):
            self.assertIsNone(decode_light_settings(raw).get_temperature_percent(temperature_range_kelvin=bounds))
        for invalid in (None, 0, 455, 0xffff):
            self.assertIsNone(replace(status, white_temperature_mired=invalid).get_color_temperature_percent(temperature_range_kelvin=bounds))
        with self.assertRaises(ValueError):
            status.get_color_temperature_percent(temperature_range_kelvin=(6500, 2700))
