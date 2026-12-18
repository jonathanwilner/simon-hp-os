#!/usr/bin/env python3
"""Unit tests for dynamic IP-based geolocation in HP-OS appearance scheduling."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    'appearance_schedule',
    ROOT / 'fleet/appearance-schedule/hp-os-appearance-schedule.py',
)
schedule = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(schedule)


class AppearanceScheduleLocationTests(unittest.TestCase):
    def test_system_ip_location_overrides_los_angeles_fallback_even_under_vpn(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_file = Path(tmp) / 'location.json'
            sys_file.write_text(json.dumps({
                'latitude': 1.28967,
                'longitude': 103.85007,
                'timezone': 'Asia/Singapore',
                'city': 'Singapore',
                'country': 'Singapore',
                'source': 'ipwho.is',
            }))
            loc = schedule.resolve_location(
                auto_location=True,
                fallback_lat=34.05,
                fallback_lon=-118.24,
                system_location_file=sys_file,
                cache_file=Path(tmp) / 'cache.json',
                system_tz_detector=lambda: 'Asia/Singapore',
                vpn_detector=lambda: True,
                ip_fetcher=lambda: (_ for _ in ()).throw(AssertionError('Must not query user IP when system IP exists')),
            )
            self.assertAlmostEqual(loc['latitude'], 1.28967)
            self.assertAlmostEqual(loc['longitude'], 103.85007)
            self.assertEqual(loc['timezone'], 'Asia/Singapore')
            self.assertEqual(loc['city'], 'Singapore')
            self.assertEqual(loc['source'], 'system-ip:ipwho.is')

    def test_stale_system_location_from_old_timezone_yields_to_new_timezone(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_file = Path(tmp) / 'location.json'
            sys_file.write_text(json.dumps({
                'latitude': 34.05,
                'longitude': -118.24,
                'timezone': 'America/Los_Angeles',
                'source': 'ipwho.is',
            }))
            old_mtime = 1_700_000_000.0
            os.utime(sys_file, (old_mtime, old_mtime))
            loc = schedule.resolve_location(
                auto_location=True,
                fallback_lat=34.05,
                fallback_lon=-118.24,
                system_location_file=sys_file,
                cache_file=Path(tmp) / 'cache.json',
                system_tz_detector=lambda: 'Asia/Shanghai',
                vpn_detector=lambda: True,
                now_epoch=old_mtime + 7200.0,
            )
            self.assertEqual(loc['source'], 'timezone:Asia/Shanghai')
            self.assertAlmostEqual(loc['latitude'], 31.23333, places=3)
            self.assertAlmostEqual(loc['longitude'], 121.46667, places=3)

    def test_user_ip_fetch_caches_and_skips_when_vpn_tunnel_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_sys = Path(tmp) / 'no-system.json'
            cache_file = Path(tmp) / 'ip-location.json'
            calls = []

            def fake_fetch():
                calls.append(1)
                return {
                    'latitude': 31.2304,
                    'longitude': 121.4737,
                    'timezone': 'Asia/Shanghai',
                    'city': 'Shanghai',
                    'country': 'China',
                    'provider': 'ipinfo.io',
                }

            # Direct connection fetches and caches once.
            first = schedule.resolve_location(
                auto_location=True,
                fallback_lat=34.05,
                fallback_lon=-118.24,
                system_location_file=missing_sys,
                cache_file=cache_file,
                system_tz_detector=lambda: 'Asia/Shanghai',
                vpn_detector=lambda: False,
                ip_fetcher=fake_fetch,
                now_epoch=10_000.0,
            )
            self.assertEqual(first['source'], 'user-ip:ipinfo.io')
            self.assertEqual(len(calls), 1)
            self.assertTrue(cache_file.is_file())

            # Within TTL, cache is returned without network fetch.
            second = schedule.resolve_location(
                auto_location=True,
                fallback_lat=34.05,
                fallback_lon=-118.24,
                system_location_file=missing_sys,
                cache_file=cache_file,
                system_tz_detector=lambda: 'Asia/Shanghai',
                vpn_detector=lambda: False,
                ip_fetcher=fake_fetch,
                now_epoch=10_600.0,
            )
            self.assertEqual(second['source'], 'user-ip-cache')
            self.assertEqual(len(calls), 1)

            # After TTL expires while VPN full-tunnel is active, user IP is NOT queried
            # (avoiding US proxy exit poisoning) and matching-timezone cache is retained.
            third = schedule.resolve_location(
                auto_location=True,
                fallback_lat=34.05,
                fallback_lon=-118.24,
                system_location_file=missing_sys,
                cache_file=cache_file,
                system_tz_detector=lambda: 'Asia/Shanghai',
                vpn_detector=lambda: True,
                ip_fetcher=fake_fetch,
                now_epoch=20_000.0,
            )
            self.assertEqual(third['source'], 'user-ip-cache-offline')
            self.assertEqual(len(calls), 1)
            self.assertAlmostEqual(third['latitude'], 31.2304)

    def test_provider_parsers_and_iso6709_zone_lookup(self):
        p1 = schedule.parse_ip_provider_payload('ipwho.is', {
            'success': True, 'latitude': 1.28967, 'longitude': 103.85007,
            'city': 'Singapore', 'country': 'Singapore', 'timezone': {'id': 'Asia/Singapore'},
        })
        self.assertEqual(p1['timezone'], 'Asia/Singapore')
        p2 = schedule.parse_ip_provider_payload('ipinfo.io', {
            'loc': '31.2222,121.4581', 'city': 'Shanghai', 'country': 'CN', 'timezone': 'Asia/Shanghai',
        })
        self.assertAlmostEqual(p2['latitude'], 31.2222)
        self.assertAlmostEqual(p2['longitude'], 121.4581)
        p3 = schedule.parse_ip_provider_payload('ip-api.com', {
            'status': 'success', 'lat': 51.5074, 'lon': -0.1278,
            'city': 'London', 'country': 'United Kingdom', 'timezone': 'Europe/London',
        })
        self.assertEqual(p3['timezone'], 'Europe/London')

        sg = schedule.lookup_timezone_coordinates('Asia/Singapore')
        self.assertIsNotNone(sg)
        self.assertTrue(0.5 < sg[0] < 2.5)
        self.assertTrue(102.0 < sg[1] < 105.0)

    def test_explicit_no_auto_location_uses_static_coordinates(self):
        loc = schedule.resolve_location(
            auto_location=False,
            fallback_lat=35.6762,
            fallback_lon=139.6503,
            system_tz_detector=lambda: 'Asia/Tokyo',
        )
        self.assertEqual(loc['source'], 'static')
        self.assertEqual((loc['latitude'], loc['longitude']), (35.6762, 139.6503))


if __name__ == '__main__':
    unittest.main()
