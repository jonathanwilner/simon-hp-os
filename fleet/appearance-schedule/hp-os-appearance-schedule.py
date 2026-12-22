#!/usr/bin/env python3
"""Apply the local sunrise/sunset mode to the running HP-OS session only."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zoneinfo
from zoneinfo import ZoneInfo

DEFAULT_SYSTEM_LOCATION_FILE = Path('/var/lib/hp-os-location/location.json')
CACHE_TTL_SECONDS = 1800
SYSTEM_STALE_OFFSET_SECONDS = 1800

VPN_IFACE_PREFIXES = (
    'tailscale',
    'CloudflareWARP',
    'fleet-hysteria',
    'tun',
    'tap',
    'wg',
    'ppp',
    'docker',
    'podman',
    'virbr',
)

ISO6709_RE = re.compile(r'^([+-])(\d{2})(\d{2})(\d{2})?([+-])(\d{3})(\d{2})(\d{2})?$')


def run(command, **kwargs):
    return subprocess.run(command, text=True, capture_output=True, timeout=15, **kwargs)


def valid_coords(latitude, longitude) -> bool:
    if isinstance(latitude, bool) or isinstance(longitude, bool):
        return False
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return False
    return math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0


def valid_timezone(tz_name) -> str | None:
    if not isinstance(tz_name, str):
        return None
    candidate = tz_name.strip()
    if not candidate:
        return None
    try:
        ZoneInfo(candidate)
        return candidate
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return None


def tz_utc_offset_seconds(tz_name: str, ref_utc: datetime | None = None) -> float | None:
    validated = valid_timezone(tz_name)
    if not validated:
        return None
    moment = ref_utc or datetime.now(timezone.utc)
    offset = moment.astimezone(ZoneInfo(validated)).utcoffset()
    return offset.total_seconds() if offset is not None else None


def extract_zone_from_path(target: str) -> str | None:
    marker = '/zoneinfo/'
    idx = target.rfind(marker)
    if idx < 0:
        return None
    candidate = target[idx + len(marker):].lstrip('/')
    for prefix in ('posix/', 'right/'):
        if candidate.startswith(prefix):
            candidate = candidate[len(prefix):]
    return valid_timezone(candidate)


def detect_system_timezone(
    localtime_path: Path = Path('/etc/localtime'),
    timezone_file: Path = Path('/etc/timezone'),
    use_timedatectl: bool = True,
) -> str | None:
    try:
        if localtime_path.is_symlink():
            zone = extract_zone_from_path(os.readlink(localtime_path))
            if zone:
                return zone
        if localtime_path.exists():
            zone = extract_zone_from_path(str(localtime_path.resolve()))
            if zone:
                return zone
    except OSError:
        pass
    if use_timedatectl:
        timedatectl = shutil.which('timedatectl') or '/usr/bin/timedatectl'
        if Path(timedatectl).is_file():
            try:
                res = subprocess.run(
                    [timedatectl, 'show', '--property=Timezone', '--value'],
                    text=True, capture_output=True, timeout=3, check=False,
                )
                if res.returncode == 0:
                    zone = valid_timezone(res.stdout)
                    if zone:
                        return zone
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        if timezone_file.is_file():
            zone = valid_timezone(timezone_file.read_text().splitlines()[0])
            if zone:
                return zone
    except (OSError, IndexError):
        pass
    return valid_timezone(os.environ.get('TZ'))


def parse_iso6709(coord: str) -> tuple[float, float]:
    match = ISO6709_RE.match(coord.strip())
    if not match:
        raise ValueError(f'Invalid ISO-6709 coordinate: {coord}')
    lat_sign, lat_d, lat_m, lat_s, lon_sign, lon_d, lon_m, lon_s = match.groups()
    lat = int(lat_d) + int(lat_m) / 60.0 + (int(lat_s) / 3600.0 if lat_s else 0.0)
    lon = int(lon_d) + int(lon_m) / 60.0 + (int(lon_s) / 3600.0 if lon_s else 0.0)
    if lat_sign == '-':
        lat = -lat
    if lon_sign == '-':
        lon = -lon
    return round(lat, 5), round(lon, 5)


def lookup_timezone_coordinates(tz_name: str | None, tz_dirs=None) -> tuple[float, float] | None:
    validated = valid_timezone(tz_name)
    if not validated:
        return None
    roots = [Path(p) for p in (tz_dirs if tz_dirs is not None else [*zoneinfo.TZPATH, '/usr/share/zoneinfo', '/etc/zoneinfo'])]
    candidates = [validated]
    for root in roots:
        tz_file = root / validated
        try:
            if tz_file.exists():
                canonical = extract_zone_from_path(str(tz_file.resolve()))
                if canonical and canonical not in candidates:
                    candidates.append(canonical)
        except OSError:
            continue
    for root in roots:
        for table_name in ('zone1970.tab', 'zone.tab'):
            table = root / table_name
            if not table.is_file():
                continue
            try:
                rows = {}
                for line in table.read_text(errors='replace').splitlines():
                    if not line or line.startswith('#'):
                        continue
                    parts = line.split('\t')
                    if len(parts) >= 3:
                        rows[parts[2].strip()] = parts[1].strip()
                for name in candidates:
                    if name in rows:
                        return parse_iso6709(rows[name])
            except (OSError, ValueError):
                continue
    return None


def is_vpn_or_virtual_iface(dev: str | None) -> bool:
    if not dev:
        return True
    return dev.startswith(VPN_IFACE_PREFIXES)


def is_user_vpn_tunnel_active() -> bool:
    ts = shutil.which('tailscale')
    if ts:
        try:
            res = subprocess.run([ts, 'status', '--json'], text=True, capture_output=True, timeout=3, check=False)
            if res.returncode == 0 and res.stdout.strip():
                if json.loads(res.stdout).get('ExitNodeStatus'):
                    return True
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    ip_bin = shutil.which('ip') or '/usr/sbin/ip'
    if Path(ip_bin).is_file():
        try:
            probe = subprocess.run([ip_bin, '-j', 'route', 'get', '1.1.1.1'], text=True, capture_output=True, timeout=3, check=False)
            if probe.returncode == 0 and probe.stdout.strip():
                routes = json.loads(probe.stdout)
                if routes:
                    return is_vpn_or_virtual_iface(routes[0].get('dev'))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return False


def parse_ip_provider_payload(provider: str, payload: dict) -> dict | None:
    if not isinstance(payload, dict):
        return None
    lat = lon = tz_name = city = country = None
    if provider == 'ipwho.is':
        if payload.get('success') is not True:
            return None
        lat = payload.get('latitude')
        lon = payload.get('longitude')
        tz_obj = payload.get('timezone')
        tz_name = tz_obj.get('id') if isinstance(tz_obj, dict) else None
        city = payload.get('city')
        country = payload.get('country')
    elif provider == 'ipinfo.io':
        loc = payload.get('loc')
        if isinstance(loc, str) and ',' in loc:
            parts = loc.split(',', 1)
            try:
                lat, lon = float(parts[0]), float(parts[1])
            except ValueError:
                return None
        tz_name = payload.get('timezone')
        city = payload.get('city')
        country = payload.get('country')
    elif provider == 'ip-api.com':
        if payload.get('status') != 'success':
            return None
        lat = payload.get('lat')
        lon = payload.get('lon')
        tz_name = payload.get('timezone')
        city = payload.get('city')
        country = payload.get('country')
    if not valid_coords(lat, lon):
        return None
    return {
        'latitude': round(float(lat), 5),
        'longitude': round(float(lon), 5),
        'timezone': valid_timezone(tz_name),
        'city': city or None,
        'country': country or None,
        'provider': provider,
    }


IP_PROVIDERS = (
    ('ipwho.is', 'https://ipwho.is/'),
    ('ipinfo.io', 'https://ipinfo.io/json'),
    ('ip-api.com', 'http://ip-api.com/json/?fields=status,country,city,lat,lon,timezone,query'),
)


def fetch_direct_ip_location(providers=IP_PROVIDERS, opener=urllib.request.urlopen) -> dict | None:
    for provider_name, url in providers:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'HP-OS-Appearance-Schedule/1.0', 'Accept': 'application/json'})
            with opener(req, timeout=4) as resp:
                payload = json.load(resp)
            parsed = parse_ip_provider_payload(provider_name, payload)
            if parsed:
                return parsed
        except Exception:
            continue
    return None


def read_system_location(path: Path, system_tz: str | None, now_epoch: float | None = None) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not valid_coords(data.get('latitude'), data.get('longitude')):
        return None
    file_tz = valid_timezone(data.get('timezone'))
    now_ts = time.time() if now_epoch is None else now_epoch
    try:
        age = max(0.0, now_ts - path.stat().st_mtime)
    except OSError:
        age = 0.0
    if file_tz and system_tz and age > SYSTEM_STALE_OFFSET_SECONDS:
        off_file = tz_utc_offset_seconds(file_tz)
        off_sys = tz_utc_offset_seconds(system_tz)
        if off_file is not None and off_sys is not None and abs(off_file - off_sys) >= 3600:
            return None
    provider = data.get('source') or data.get('provider')
    return {
        'latitude': round(float(data['latitude']), 5),
        'longitude': round(float(data['longitude']), 5),
        'timezone': file_tz or system_tz,
        'city': data.get('city') or None,
        'country': data.get('country') or None,
        'source': f'system-ip:{provider}' if provider else 'system-ip',
    }


def resolve_location(
    auto_location: bool,
    fallback_lat: float,
    fallback_lon: float,
    system_location_file: Path = DEFAULT_SYSTEM_LOCATION_FILE,
    cache_file: Path | None = None,
    system_tz_detector=detect_system_timezone,
    vpn_detector=is_user_vpn_tunnel_active,
    ip_fetcher=fetch_direct_ip_location,
    tz_dirs=None,
    now_epoch: float | None = None,
) -> dict:
    system_tz = system_tz_detector()
    if not auto_location:
        return {
            'latitude': fallback_lat,
            'longitude': fallback_lon,
            'timezone': system_tz,
            'city': None,
            'country': None,
            'source': 'static',
        }

    now_ts = time.time() if now_epoch is None else now_epoch

    # Tier 1: Host physical-interface IP geolocation record (/var/lib/hp-os-location/location.json).
    sys_loc = read_system_location(system_location_file, system_tz, now_epoch=now_ts)
    if sys_loc:
        return sys_loc

    # Tier 2: Direct user-space IP geolocation (only when no full-tunnel VPN/TUN is active) + 30-min cache.
    if cache_file is None:
        cache_root = Path(os.environ.get('XDG_CACHE_HOME', str(Path.home() / '.cache')))
        cache_file = cache_root / 'hp-os/ip-location.json'

    cached = None
    cached_tz_matches = False
    if cache_file.is_file():
        try:
            raw_cache = json.loads(cache_file.read_text())
            if isinstance(raw_cache, dict) and valid_coords(raw_cache.get('latitude'), raw_cache.get('longitude')):
                cached = raw_cache
                cache_tz = valid_timezone(cached.get('timezone')) or valid_timezone(cached.get('system_timezone'))
                if not cache_tz or not system_tz:
                    cached_tz_matches = True
                else:
                    off_c = tz_utc_offset_seconds(cache_tz)
                    off_s = tz_utc_offset_seconds(system_tz)
                    cached_tz_matches = (off_c == off_s)
                fetched_at = float(cached.get('fetched_at', 0.0))
                if cached_tz_matches and 0 <= (now_ts - fetched_at) < CACHE_TTL_SECONDS:
                    return {
                        'latitude': round(float(cached['latitude']), 5),
                        'longitude': round(float(cached['longitude']), 5),
                        'timezone': valid_timezone(cached.get('timezone')) or system_tz,
                        'city': cached.get('city') or None,
                        'country': cached.get('country') or None,
                        'source': 'user-ip-cache',
                    }
        except (OSError, ValueError, TypeError):
            cached = None

    if not vpn_detector():
        fetched = ip_fetcher()
        if fetched:
            record = {
                **fetched,
                'system_timezone': system_tz,
                'fetched_at': now_ts,
            }
            try:
                write_state(cache_file, json.dumps(record, indent=2) + '\n')
            except OSError:
                pass
            return {
                'latitude': fetched['latitude'],
                'longitude': fetched['longitude'],
                'timezone': fetched.get('timezone') or system_tz,
                'city': fetched.get('city'),
                'country': fetched.get('country'),
                'source': f"user-ip:{fetched.get('provider', 'direct')}",
            }

    if cached and cached_tz_matches:
        return {
            'latitude': round(float(cached['latitude']), 5),
            'longitude': round(float(cached['longitude']), 5),
            'timezone': valid_timezone(cached.get('timezone')) or system_tz,
            'city': cached.get('city') or None,
            'country': cached.get('country') or None,
            'source': 'user-ip-cache-offline',
        }

    # Tier 3: Offline/VPN fallback from the system's active IANA timezone in zone1970.tab.
    tz_coords = lookup_timezone_coordinates(system_tz, tz_dirs=tz_dirs)
    if tz_coords:
        return {
            'latitude': tz_coords[0],
            'longitude': tz_coords[1],
            'timezone': system_tz,
            'city': None,
            'country': None,
            'source': f'timezone:{system_tz}',
        }

    # Tier 4: Configured static fallback.
    return {
        'latitude': fallback_lat,
        'longitude': fallback_lon,
        'timezone': system_tz,
        'city': None,
        'country': None,
        'source': 'static-fallback',
    }


def coordinates(latitude, longitude):
    return [f'{abs(latitude)}{"N" if latitude >= 0 else "S"}',
            f'{abs(longitude)}{"E" if longitude >= 0 else "W"}']


def solar_status(sunwait, latitude, longitude, timezone_name=None, location_meta=None):
    coords = coordinates(latitude, longitude)
    tz_valid = valid_timezone(timezone_name)
    tz_obj = ZoneInfo(tz_valid) if tz_valid else None
    env = dict(os.environ)
    if tz_valid:
        env['TZ'] = tz_valid
    result = run([sunwait, 'poll', 'daylight', *coords], env=env)
    if result.returncode not in (2, 3):
        raise RuntimeError('sunwait failed: ' + result.stderr)
    now = datetime.now(tz_obj) if tz_obj else datetime.now().astimezone()
    events = []
    for offset in (0, 1):
        day = now.date() + timedelta(days=offset)
        result_list = run([sunwait, 'list', '1', 'daylight', 'd', str(day.day),
                           'm', str(day.month), 'y', str(day.year % 100), *coords], env=env, check=True)
        for name, value in zip(('sunrise', 'sunset'), result_list.stdout.strip().split(',')):
            try:
                hour, minute = map(int, value.strip().split(':'))
                # Resolve the target/host timezone separately for each date, including DST.
                if tz_obj:
                    at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz_obj)
                else:
                    at = datetime(day.year, day.month, day.day, hour, minute).astimezone()
            except ValueError:
                continue  # Polar day/night has no transition on this date.
            events.append({'event': name, 'at': at.isoformat()})
    future = [event for event in events if datetime.fromisoformat(event['at']) > now]
    loc_info = {'latitude': latitude, 'longitude': longitude}
    if isinstance(location_meta, dict):
        for key in ('source', 'timezone', 'city', 'country'):
            if location_meta.get(key) is not None:
                loc_info[key] = location_meta[key]
    return {'mode': 'light' if result.returncode == 2 else 'dark',
            'location': loc_info,
            'checked_at': now.isoformat(), 'events': events,
            'next_transition': min(future, key=lambda item: item['at']) if future else None}


def session_identity(path):
    # /proc stat comm may contain spaces or parentheses; field 22 is starttime.
    return path.joinpath('stat').read_text().rsplit(')', 1)[1].split()[19]


def resolve_qs_executable(raw_arg0: str) -> str:
    exe = Path(raw_arg0)
    if exe.name in ('.quickshell-wrapped', '.qs-wrapped'):
        sibling = exe.with_name('qs')
        if sibling.is_file():
            return str(sibling)
    return raw_arg0


def find_session(proc=Path('/proc')):
    found = []
    if not proc.is_dir():
        return None
    for path in proc.iterdir():
        if not path.name.isdigit():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            args = path.joinpath('cmdline').read_bytes().decode(errors='replace').split('\0')
            if not args or Path(args[0]).name not in ('qs', 'quickshell', '.quickshell-wrapped', '.qs-wrapped') or '-p' not in args:
                continue
            runtime = args[args.index('-p') + 1]
            if '-hp-os-runtime-' not in runtime or not runtime.endswith('/share/quickshell/inir'):
                continue
            env = dict(item.split('=', 1) for item in path.joinpath('environ').read_bytes().decode(errors='replace').split('\0') if '=' in item)
            if env.get('INIR_SAFE_PREVIEW') == '1' or env.get('INIR_STANDALONE_WINDOW') == '1':
                continue
            if not env.get('DBUS_SESSION_BUS_ADDRESS') or not env.get('WAYLAND_DISPLAY'):
                continue
            found.append({'pid': int(path.name), 'start': session_identity(path),
                          'executable': resolve_qs_executable(args[0]), 'env': env, 'proc': path})
        except (OSError, ValueError, IndexError):
            continue
    if len(found) > 1:
        raise RuntimeError('Multiple HP-OS shells found; refusing an ambiguous target')
    return found[0] if found else None


def resolve_appearance_binary(explicit: str | None, session: dict) -> str:
    if explicit:
        return explicit
    launcher = session.get('env', {}).get('HP_OS_LAUNCHER')
    if launcher:
        sibling = Path(launcher).with_name('hp-os-appearance')
        if sibling.is_file():
            return str(sibling)
    candidates = [
        shutil.which('hp-os-appearance'),
        str(Path.home() / '.nix-profile/bin/hp-os-appearance'),
        f'/etc/profiles/per-user/{Path.home().name}/bin/hp-os-appearance',
        '/run/current-system/sw/bin/hp-os-appearance',
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError('Unable to locate hp-os-appearance executable')


def check_session(session):
    if session_identity(session['proc']) != session['start']:
        raise RuntimeError('HP-OS session changed; retry on the next timer tick')


def write_state(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as output:
        output.write(text)
        temporary = output.name
    os.replace(temporary, path)


def should_apply_solar_mode(current: dict, previous: dict | None, solar_mode: str) -> bool:
    """Return True when the solar mode should drive the shell, respecting manual toggles within a solar window."""
    hpos_pref = str(current.get('hposAppearance') or '').strip().lower()
    if hpos_pref == 'auto':
        return current.get('mode') != solar_mode
    if not isinstance(previous, dict):
        return True
    prev_solar = previous.get('solar_mode') or previous.get('mode')
    # Transition only when sunrise or sunset actually changes the solar phase.
    return prev_solar != solar_mode


def apply(session, status, appearance, state):
    check_session(session)
    appearance_bin = resolve_appearance_binary(appearance, session)
    env = dict(os.environ)
    for name in ('DBUS_SESSION_BUS_ADDRESS', 'WAYLAND_DISPLAY', 'DISPLAY', 'XDG_RUNTIME_DIR',
                 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_STATE_HOME', 'XDG_CURRENT_DESKTOP'):
        if name in session['env']:
            env[name] = session['env'][name]
    ipc = [session['executable'], 'ipc', '--pid', str(session['pid']), 'call', 'colorMode']
    current = json.loads(run([*ipc, 'get'], env=env, check=True).stdout)
    try:
        previous = json.loads(state.read_text()).get('applied')
    except (OSError, ValueError):
        previous = None
    drive_solar = should_apply_solar_mode(current, previous, status['mode'])
    effective_mode = status['mode'] if drive_solar else (current.get('mode') if current.get('mode') in ('light', 'dark') else status['mode'])
    identity = {'pid': session['pid'], 'start': session['start'], 'mode': effective_mode,
                'solar_mode': status['mode'], 'publisher': str(Path(appearance_bin).resolve())}
    if drive_solar or previous != identity:
        check_session(session)
        if drive_solar and current.get('mode') != status['mode']:
            hpos_pref = str(current.get('hposAppearance') or '').strip().lower()
            target_arg = f"auto:{status['mode']}" if hpos_pref == 'auto' else status['mode']
            res = run([*ipc, 'set', target_arg], env=env, check=True)
            if 'Unknown mode' in (res.stdout or ''):
                run([*ipc, 'set', status['mode']], env=env, check=True)
        # Use the tested publisher on the live private bus and the user bus.
        run([appearance_bin, effective_mode], env=env, check=True)
        check_session(session)
        owner = Path(env.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'hp-os/appearance-owner'
        # The publisher's parent is this short-lived timer, so retain shell ownership.
        write_state(owner, str(session['pid']) + '\n')
    if not drive_solar and current.get('mode') != status['mode']:
        status['manual_override'] = effective_mode
    status['applied'] = identity
    write_state(state, json.dumps(status, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--auto-location', action=argparse.BooleanOptionalAction, default=True,
                        help='Resolve coordinates from IP geolocation / system timezone instead of static coordinates')
    parser.add_argument('--system-location-file', type=Path, default=DEFAULT_SYSTEM_LOCATION_FILE,
                        help='Physical-interface IP geolocation JSON maintained by the host location daemon')
    parser.add_argument('--cache-file', type=Path, default=None,
                        help='User IP geolocation cache path')
    parser.add_argument('--latitude', type=float, default=34.05)
    parser.add_argument('--longitude', type=float, default=-118.24)
    parser.add_argument('--sunwait', default='sunwait')
    parser.add_argument('--appearance', default=None)
    parser.add_argument('--status', action='store_true', help='Report solar times and session without changes')
    parser.add_argument('--check-active-session', action='store_true', help='Exit 0 when an HP-OS shell is running, else 1')
    args = parser.parse_args()
    if args.check_active_session:
        return 0 if find_session() is not None else 1
    loc = resolve_location(
        auto_location=args.auto_location,
        fallback_lat=args.latitude,
        fallback_lon=args.longitude,
        system_location_file=args.system_location_file,
        cache_file=args.cache_file,
    )
    status = solar_status(
        args.sunwait,
        loc['latitude'],
        loc['longitude'],
        timezone_name=loc.get('timezone'),
        location_meta=loc,
    )
    session = find_session()
    status['session_pid'] = session['pid'] if session else None
    status['active'] = session is not None
    if session and not args.status:
        state = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'hp-os/appearance-schedule.json'
        apply(session, status, args.appearance, state)
    print(json.dumps(status, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
