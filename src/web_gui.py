"""Local web-based GUI for phockup.

Starts a small standard-library HTTP server bound to localhost, serves the
single-page interface from ``src/gui_web`` and runs ``phockup.py`` in a
subprocess. Using the browser avoids compatibility problems of the old
Apple-provided Tk 8.5 on current macOS releases and needs no extra packages.
"""
import argparse
import codecs
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from src.gui_options import (DATE_FORMAT_PRESETS, DEFAULT_OPTIONS,
                             REGEX_EXAMPLE, build_cli_args,
                             date_format_example, format_command,
                             validate_options)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHOCKUP_SCRIPT = os.path.join(BASE_DIR, 'phockup.py')
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gui_web')

STATIC_ROUTES = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/index.html': ('index.html', 'text/html; charset=utf-8'),
    '/styles.css': ('styles.css', 'text/css; charset=utf-8'),
    '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
}


def read_version():
    try:
        with open(PHOCKUP_SCRIPT, encoding='utf-8') as handle:
            for line in handle:
                if line.startswith('__version__'):
                    return line.split('=', 1)[1].strip().strip('\'"')
    except (OSError, IndexError):
        pass
    return ''


EXIFTOOL_FALLBACK_VERSION = '13.70'
HTTP_USER_AGENT = 'PhockupGUI/1.0'
_install_lock = threading.Lock()
_tqdm_install_lock = threading.Lock()


def tools_dir():
    """Directory where the GUI stores tools downloaded on the user's behalf."""
    if sys.platform == 'darwin':
        base = os.path.join(
            os.path.expanduser('~'), 'Library', 'Application Support', 'PhockupGUI'
        )
    elif os.name == 'nt':
        base = os.path.join(
            os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'PhockupGUI'
        )
    else:
        data_home = os.environ.get('XDG_DATA_HOME') or os.path.join(
            os.path.expanduser('~'), '.local', 'share'
        )
        base = os.path.join(data_home, 'phockup-gui')
    return os.path.join(base, 'tools')


def config_dir():
    """Directory where the GUI stores user preferences."""
    if sys.platform == 'darwin':
        return os.path.join(
            os.path.expanduser('~'), 'Library', 'Application Support', 'PhockupGUI'
        )
    if os.name == 'nt':
        return os.path.join(
            os.environ.get('APPDATA')
            or os.environ.get('LOCALAPPDATA')
            or os.path.expanduser('~'),
            'PhockupGUI',
        )
    config_home = os.environ.get('XDG_CONFIG_HOME') or os.path.join(
        os.path.expanduser('~'), '.config'
    )
    return os.path.join(config_home, 'phockup-gui')


def settings_path():
    return os.path.join(config_dir(), 'settings.json')


def sanitize_settings(data):
    """Return a complete options dict with only known keys and valid types."""
    result = dict(DEFAULT_OPTIONS)
    if not isinstance(data, dict):
        return result
    for key, default in DEFAULT_OPTIONS.items():
        if key not in data:
            continue
        value = data[key]
        if isinstance(default, bool):
            if isinstance(value, bool):
                result[key] = value
            elif isinstance(value, str):
                result[key] = value.strip().lower() in ('1', 'true', 'yes', 'on')
            else:
                result[key] = bool(value)
        else:
            result[key] = '' if value is None else str(value)
    if result['mode'] not in ('copy', 'move', 'link'):
        result['mode'] = 'copy'
    if result['file_type'] not in ('all', 'image', 'video'):
        result['file_type'] = 'all'
    if result['verbosity'] not in ('normal', 'debug', 'quiet', 'progress'):
        result['verbosity'] = 'normal'
    return result


def load_saved_settings():
    path = settings_path()
    try:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return dict(DEFAULT_OPTIONS)
    return sanitize_settings(data)


def save_saved_settings(data):
    settings = sanitize_settings(data)
    path = settings_path()
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.settings-', suffix='.json', dir=directory, text=True
    )
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            json.dump(settings, handle, ensure_ascii=False, indent=2)
            handle.write('\n')
        os.replace(temporary, path)
    except Exception:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise
    return settings, path


def clear_saved_settings():
    path = settings_path()
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError as exc:
        raise RuntimeError(f'Nie udało się usunąć zapisanych ustawień: {exc}')


def bundled_exiftool_path():
    executable = 'exiftool.exe' if os.name == 'nt' else 'exiftool'
    candidate = os.path.join(tools_dir(), 'exiftool', executable)
    if os.path.isfile(candidate):
        if os.name == 'nt' or os.access(candidate, os.X_OK):
            return candidate
    return None


def bundled_tqdm_path():
    python_dir = os.path.join(tools_dir(), 'python')
    if os.path.isdir(os.path.join(python_dir, 'tqdm')):
        return python_dir
    return None


def tqdm_location():
    bundled = bundled_tqdm_path()
    if bundled:
        return os.path.join(bundled, 'tqdm')
    try:
        spec = importlib.util.find_spec('tqdm')
    except (ImportError, ValueError):
        spec = None
    if spec is not None and spec.origin:
        origin = spec.origin
        if os.path.basename(origin).startswith('__init__'):
            return os.path.dirname(origin)
        return origin
    return None


def environment():
    env = os.environ.copy()
    # Browser-launched and Finder-launched apps on macOS often miss Homebrew
    # and /usr/local paths in PATH.
    extra_paths = ['/opt/homebrew/bin', '/usr/local/bin']
    current = env.get('PATH', '')
    parts = [part for part in current.split(os.pathsep) if part]
    for path in extra_paths:
        if os.path.isdir(path) and path not in parts:
            parts.append(path)
    bundled = bundled_exiftool_path()
    if bundled:
        bundled_dir = os.path.dirname(bundled)
        parts = [bundled_dir] + [part for part in parts if part != bundled_dir]
    env['PATH'] = os.pathsep.join(parts)

    bundled_python = bundled_tqdm_path()
    if bundled_python:
        existing = env.get('PYTHONPATH', '')
        python_parts = [part for part in existing.split(os.pathsep) if part]
        python_parts = [bundled_python] + [
            part for part in python_parts if part != bundled_python
        ]
        env['PYTHONPATH'] = os.pathsep.join(python_parts)
    env['PYTHONUNBUFFERED'] = '1'
    return env


def find_exiftool(env_path=None):
    bundled = bundled_exiftool_path()
    if bundled:
        return bundled
    if env_path is None:
        env_path = environment().get('PATH', '')
    return shutil.which('exiftool', path=env_path)


def dependency_status():
    env_path = environment().get('PATH', '')
    exiftool_path = find_exiftool(env_path)
    tqdm_path = tqdm_location()
    return {
        'exiftool': exiftool_path is not None,
        'exiftool_path': exiftool_path or '',
        'tqdm': tqdm_path is not None,
        'tqdm_path': tqdm_path or '',
        'tools_dir': tools_dir(),
    }


def validation_errors(options):
    errors = validate_options(options)
    deps = dependency_status()
    if (
        not deps['tqdm']
        and str(options.get('verbosity', '')).lower() == 'progress'
    ):
        errors.append(
            'Opcja --progress wymaga modułu Python „tqdm” — użyj przycisku '
            '„Zainstaluj tqdm” w sekcji Zależności.'
        )
    if not deps['exiftool']:
        errors.append(
            'Brak programu „exiftool” — użyj przycisku „Pobierz exiftool” '
            'w sekcji Zależności albo zainstaluj go w systemie.'
        )
    return errors


def tqdm_requirement():
    path = os.path.join(BASE_DIR, 'requirements.txt')
    try:
        with open(path, encoding='utf-8') as handle:
            for line in handle:
                requirement = line.split('#', 1)[0].strip()
                if requirement.lower().startswith('tqdm'):
                    return requirement
    except OSError:
        pass
    return 'tqdm'


def install_tqdm():
    """Install tqdm into the GUI tools folder so it needs no system changes."""
    if not _tqdm_install_lock.acquire(blocking=False):
        raise RuntimeError('Instalacja tqdm już trwa.')
    tools_root = tools_dir()
    staging = os.path.join(
        tools_root, f'.tqdm-staging-{os.getpid()}-{int(time.time())}'
    )
    details = []
    try:
        os.makedirs(tools_root, exist_ok=True)
        requirement = tqdm_requirement()
        command = [
            sys.executable,
            '-m',
            'pip',
            'install',
            '--disable-pip-version-check',
            '--no-input',
            '--target',
            staging,
            requirement,
        ]
        details.append(f'Instalowanie pakietu {requirement}…')
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=180,
                env=environment(),
            )
        except FileNotFoundError as exc:
            raise RuntimeError(f'Nie znaleziono pip dla tego Pythona: {exc}')
        except subprocess.SubprocessError as exc:
            raise RuntimeError(f'Nie udało się uruchomić pip: {exc}')
        if result.returncode != 0:
            output = ((result.stderr or '') + '\n' + (result.stdout or '')).strip()
            last_line = output.splitlines()[-1] if output else 'nieznany błąd'
            raise RuntimeError(f'Nie udało się zainstalować tqdm: {last_line}')
        if not os.path.isdir(os.path.join(staging, 'tqdm')):
            raise RuntimeError('Instalacja nie utworzyła pakietu tqdm.')

        test_env = environment()
        existing = test_env.get('PYTHONPATH', '')
        test_env['PYTHONPATH'] = staging + (
            os.pathsep + existing if existing else ''
        )
        try:
            check = subprocess.run(
                [
                    sys.executable,
                    '-c',
                    'import tqdm; print(tqdm.__version__)',
                ],
                capture_output=True,
                text=True,
                timeout=30,
                env=test_env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f'Nie udało się sprawdzić tqdm: {exc}')
        version_output = (check.stdout or '').strip()
        if check.returncode != 0 or not version_output:
            error_text = (check.stderr or '').strip() or 'brak komunikatu błędu'
            raise RuntimeError(f'Zainstalowanego tqdm nie można zaimportować: {error_text}')
        version = version_output.splitlines()[0].strip()

        target = os.path.join(tools_root, 'python')
        if os.path.isdir(target):
            shutil.rmtree(target)
        elif os.path.exists(target):
            os.remove(target)
        os.replace(staging, target)
        staging = None
        details.append(f'Zainstalowano tqdm {version}.')
        details.append(f'Folder pakietów: {target}')
        return {
            'ok': True,
            'version': version,
            'path': os.path.join(target, 'tqdm'),
            'tools_dir': tools_root,
            'details': details,
            'dependencies': dependency_status(),
        }
    finally:
        if staging and os.path.exists(staging):
            shutil.rmtree(staging, ignore_errors=True)
        _tqdm_install_lock.release()


def latest_exiftool_version():
    request = urllib.request.Request(
        'https://exiftool.org/', headers={'User-Agent': HTTP_USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            html = response.read(300_000).decode('utf-8', 'replace')
        match = re.search(r'Version\s+([0-9]+(?:\.[0-9]+)+)', html)
        if match:
            return match.group(1)
    except (OSError, urllib.error.URLError):
        pass
    return EXIFTOOL_FALLBACK_VERSION


def download_file(url, destination):
    request = urllib.request.Request(
        url, headers={'User-Agent': HTTP_USER_AGENT}
    )
    total = 0
    with urllib.request.urlopen(request, timeout=60) as response, open(
        destination, 'wb'
    ) as output:
        while True:
            chunk = response.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > 100 * 1024 * 1024:
                raise RuntimeError('Pobierany plik jest zbyt duży.')
            output.write(chunk)
    if total < 1024:
        raise RuntimeError('Pobrany plik jest nieprawidłowy lub pusty.')


def safe_extract_tar(archive_path, destination):
    base = os.path.realpath(destination)
    with tarfile.open(archive_path, 'r:gz') as archive:
        for member in archive.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise RuntimeError('Archiwum zawiera nieobsługiwane wpisy.')
            target = os.path.realpath(os.path.join(destination, member.name))
            if target != base and not target.startswith(base + os.sep):
                raise RuntimeError('Archiwum zawiera niebezpieczną ścieżkę.')
        archive.extractall(destination)


def safe_extract_zip(archive_path, destination):
    base = os.path.realpath(destination)
    with zipfile.ZipFile(archive_path) as archive:
        for info in archive.infolist():
            target = os.path.realpath(os.path.join(destination, info.filename))
            if target != base and not target.startswith(base + os.sep):
                raise RuntimeError('Archiwum zawiera niebezpieczną ścieżkę.')
        archive.extractall(destination)


def verify_exiftool(executable):
    try:
        result = subprocess.run(
            [executable, '-ver'],
            capture_output=True,
            text=True,
            timeout=30,
            env=environment(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f'Nie udało się uruchomić exiftool: {exc}')
    output = (result.stdout or '').strip()
    if result.returncode != 0 or not output:
        details = (result.stderr or '').strip() or 'brak komunikatu błędu'
        raise RuntimeError(f'exiftool nie przeszedł testu działania: {details}')
    return output.splitlines()[0].strip()


def install_exiftool():
    """Download the official ExifTool release into the GUI tools directory."""
    if not _install_lock.acquire(blocking=False):
        raise RuntimeError('Instalacja exiftool już trwa.')
    details = []
    staging = None
    temp_root = tempfile.mkdtemp(prefix='phockup-exiftool-')
    try:
        tools_root = tools_dir()
        os.makedirs(tools_root, exist_ok=True)
        version = latest_exiftool_version()
        details.append(f'Najnowsza wersja exiftool: {version}.')

        staging = os.path.join(
            tools_root, f'.exiftool-staging-{os.getpid()}-{int(time.time())}'
        )
        extract_dir = os.path.join(temp_root, 'extract')
        os.makedirs(extract_dir)

        if os.name == 'nt':
            filename = f'exiftool-{version}_64.zip'
            url = (
                'https://sourceforge.net/projects/exiftool/files/'
                f'{filename}/download'
            )
            archive = os.path.join(temp_root, filename)
            details.append(f'Pobieranie {filename}…')
            download_file(url, archive)
            safe_extract_zip(archive, extract_dir)

            exe_source = None
            for root, _dirs, files in os.walk(extract_dir):
                for name in files:
                    if name in ('exiftool.exe', 'exiftool(-k).exe'):
                        exe_source = os.path.join(root, name)
                        break
                if exe_source:
                    break
            if exe_source is None:
                raise RuntimeError('Nie znaleziono exiftool.exe w archiwum.')
            shutil.copytree(os.path.dirname(exe_source), staging)
            staged_executable = os.path.join(staging, 'exiftool.exe')
            if os.path.basename(exe_source) != 'exiftool.exe':
                os.replace(
                    os.path.join(staging, os.path.basename(exe_source)),
                    staged_executable,
                )
        else:
            if shutil.which('perl', path=environment().get('PATH', '')) is None:
                raise RuntimeError(
                    'Do działania exiftool wymagany jest Perl, '
                    'którego nie znaleziono w PATH.'
                )
            filename = f'Image-ExifTool-{version}.tar.gz'
            url = (
                'https://sourceforge.net/projects/exiftool/files/'
                f'{filename}/download'
            )
            archive = os.path.join(temp_root, filename)
            details.append(f'Pobieranie {filename}…')
            download_file(url, archive)
            safe_extract_tar(archive, extract_dir)

            source_dir = None
            for entry in sorted(os.listdir(extract_dir)):
                candidate = os.path.join(extract_dir, entry)
                if os.path.isfile(os.path.join(candidate, 'exiftool')):
                    source_dir = candidate
                    break
            if source_dir is None:
                if os.path.isfile(os.path.join(extract_dir, 'exiftool')):
                    source_dir = extract_dir
                else:
                    raise RuntimeError('Nie znaleziono pliku exiftool w archiwum.')
            shutil.copytree(source_dir, staging)
            staged_executable = os.path.join(staging, 'exiftool')
            os.chmod(staged_executable, 0o755)

        details.append('Rozpakowano archiwum do folderu narzędzi.')
        installed_version = verify_exiftool(staged_executable)
        details.append(f'Zweryfikowano exiftool {installed_version}.')

        target = os.path.join(tools_root, 'exiftool')
        if os.path.isdir(target):
            shutil.rmtree(target)
        elif os.path.exists(target):
            os.remove(target)
        os.replace(staging, target)
        staging = None

        executable_name = 'exiftool.exe' if os.name == 'nt' else 'exiftool'
        final_executable = os.path.join(target, executable_name)
        details.append(f'Zainstalowano w folderze: {target}')
        return {
            'ok': True,
            'version': installed_version,
            'path': final_executable,
            'tools_dir': tools_root,
            'details': details,
            'dependencies': dependency_status(),
        }
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)
        if staging and os.path.exists(staging):
            shutil.rmtree(staging, ignore_errors=True)
        _install_lock.release()


def classify_line(line):
    if ' - [ERROR] - ' in line or line.startswith('[ERROR]'):
        return 'error'
    if ' - [WARNING] - ' in line or line.startswith('[WARNING]'):
        return 'warning'
    return 'line'


ANSI_ESCAPE_RE = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
TQDM_PROGRESS_RE = re.compile(
    r'(?P<percent>\d{1,3})%\s*\|[^|]*\|\s*'
    r'(?P<current>[\d,]+)/(?P<total>[\d,]+)\s*'
    r'\[(?P<elapsed>[^<\],]*)(?:<(?P<remaining>[^,\]]*))?'
    r'(?:,\s*(?P<rate>[^\]]*))?\]'
)


def parse_progress_line(line):
    """Extract structured progress data from a tqdm progress line."""
    if not line:
        return None
    match = TQDM_PROGRESS_RE.search(ANSI_ESCAPE_RE.sub('', line))
    if not match:
        return None
    try:
        current = int(match.group('current').replace(',', ''))
        total = int(match.group('total').replace(',', ''))
    except ValueError:
        return None
    return {
        'percent': max(0, min(100, int(match.group('percent')))),
        'current': current,
        'total': total,
        'elapsed': (match.group('elapsed') or '').strip(),
        'remaining': (match.group('remaining') or '').strip(),
        'rate': (match.group('rate') or '').strip(),
    }


def progress_details(text):
    """Add UI labels and folder context to parsed tqdm progress data."""
    info = parse_progress_line(text)
    if not info:
        return None
    clean = ANSI_ESCAPE_RE.sub('', text)
    match = TQDM_PROGRESS_RE.search(clean)
    description = clean[:match.start()].strip().rstrip(':').strip()
    folder = ''
    folder_match = re.match(r"Progressing:\s*'(?P<folder>.*)'$", description)
    if folder_match:
        folder = folder_match.group('folder')
        description = 'Postęp sortowania'
    info.update({
        'description': description,
        'folder': folder,
        'raw': text,
    })
    return info


WINDOWS_DRIVE_TYPES = {
    2: 'Wymienny',
    3: 'Lokalny',
    4: 'Sieciowy',
    5: 'CD/DVD',
    6: 'RAM',
}


def _windows_drive_roots():
    try:
        if hasattr(os, 'listdrives'):
            return list(os.listdrives())
    except OSError:
        pass
    try:
        import ctypes
        mask = ctypes.windll.kernel32.GetLogicalDrives()
    except (AttributeError, ImportError, OSError):
        return []
    return [
        f'{chr(ord("A") + index)}:\\'
        for index in range(26)
        if mask & (1 << index)
    ]


def _windows_drive_info(root):
    label = ''
    kind = ''
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        drive_type = kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
        kind = WINDOWS_DRIVE_TYPES.get(drive_type, '')
        buffer = ctypes.create_unicode_buffer(261)
        if kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            buffer,
            len(buffer),
            None,
            None,
            None,
            None,
            0,
        ):
            label = buffer.value
    except (AttributeError, ImportError, OSError, ValueError):
        pass
    letter = root[:2]
    detail = label or kind
    name = f'{letter} ({detail})' if detail else letter
    return {
        'path': root,
        'name': name,
        'label': label,
        'kind': kind,
    }


def _mount_children(base, depth=1):
    paths = []
    if not os.path.isdir(base):
        return paths
    try:
        with os.scandir(base) as iterator:
            children = sorted(iterator, key=lambda item: item.name.casefold())
    except OSError:
        return paths
    for entry in children:
        if entry.name.startswith('.'):
            continue
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        paths.append(entry.path)
        if depth > 1:
            paths.extend(_mount_children(entry.path, depth - 1))
    return paths


def list_drives():
    """List available drives or mount points that can be browsed."""
    if os.name == 'nt':
        roots = sorted(
            {root for root in _windows_drive_roots() if root},
            key=lambda root: root.casefold(),
        )
        return [_windows_drive_info(root) for root in roots]

    candidates = [('/', 'Systemowy (/)')]
    if sys.platform == 'darwin':
        for path in _mount_children('/Volumes'):
            candidates.append((path, os.path.basename(path) or path))
    else:
        for base in ('/mnt', '/media', '/run/media'):
            for path in _mount_children(base, depth=2):
                candidates.append((path, os.path.basename(path) or path))

    drives = []
    seen = set()
    for path, name in candidates:
        key = os.path.normcase(os.path.realpath(path))
        if key in seen:
            continue
        seen.add(key)
        drives.append({
            'path': path,
            'name': name,
            'label': '' if path == '/' else os.path.basename(path),
            'kind': 'system' if path == '/' else 'mount',
        })
    return drives


def normalize_directory_input(raw_path):
    text = (raw_path or '').strip() or os.path.expanduser('~')
    text = os.path.expanduser(text)
    if os.name == 'nt' and re.fullmatch(r'[A-Za-z]:', text):
        text += '\\'
    return os.path.abspath(text)


def current_drive(raw_path, drives=None):
    if drives is None:
        drives = list_drives()
    try:
        path = os.path.abspath(os.path.expanduser(raw_path or '~'))
    except (OSError, TypeError, ValueError):
        return ''
    if os.name == 'nt':
        normalized_path = path.replace('/', '\\').casefold()
        for drive in drives:
            drive_path = str(drive.get('path') or '')
            if not drive_path:
                continue
            prefix = drive_path.replace('/', '\\').rstrip('\\').casefold()
            if normalized_path == prefix or normalized_path.startswith(prefix + '\\'):
                return drive_path
        return ''
    normalized_path = os.path.normpath(path)
    best = ''
    best_length = -1
    for drive in drives:
        drive_path = str(drive.get('path') or '')
        if not drive_path:
            continue
        drive_norm = os.path.normpath(drive_path)
        if drive_norm == os.sep:
            matches = normalized_path.startswith(os.sep)
        else:
            matches = (
                normalized_path == drive_norm
                or normalized_path.startswith(drive_norm + os.sep)
            )
        if matches and len(drive_norm) > best_length:
            best = drive_path
            best_length = len(drive_norm)
    return best


def list_directory(raw_path):
    path = normalize_directory_input(raw_path)
    if not os.path.exists(path):
        return {
            'ok': False,
            'path': path,
            'parent': os.path.dirname(path),
            'entries': [],
            'error': 'Folder nie istnieje.',
        }
    if not os.path.isdir(path):
        return {
            'ok': False,
            'path': path,
            'parent': os.path.dirname(path),
            'entries': [],
            'error': 'Wybrana ścieżka nie jest folderem.',
        }
    try:
        names = os.listdir(path)
    except OSError as exc:
        return {
            'ok': False,
            'path': path,
            'parent': os.path.dirname(path),
            'entries': [],
            'error': f'Nie można odczytać folderu: {exc}',
        }
    entries = []
    for name in names:
        full_path = os.path.join(path, name)
        try:
            if os.path.isdir(full_path):
                entries.append({
                    'name': name,
                    'path': full_path,
                    'hidden': name.startswith('.'),
                })
        except OSError:
            continue
    entries.sort(key=lambda item: (item['hidden'], item['name'].casefold()))
    parent = os.path.dirname(path)
    if parent == path:
        parent = None
    return {
        'ok': True,
        'path': path,
        'parent': parent,
        'entries': entries,
    }


def make_directory(parent, name):
    name = (name or '').strip()
    if not name or name in ('.', '..'):
        raise ValueError('Podaj poprawną nazwę folderu.')
    separators = {os.path.sep}
    if os.path.altsep:
        separators.add(os.path.altsep)
    if any(separator in name for separator in separators):
        raise ValueError('Nazwa folderu nie może zawierać separatorów ścieżki.')
    base = os.path.abspath(os.path.expanduser(parent or '~'))
    if not os.path.isdir(base):
        raise ValueError('Folder nadrzędny nie istnieje.')
    target = os.path.join(base, name)
    os.makedirs(target, exist_ok=True)
    return target


class JobManager:
    """Runs one phockup subprocess and buffers its streamed output."""

    def __init__(self):
        self.lock = threading.Lock()
        self.lines = []
        self.running = False
        self.returncode = None
        self.progress = ''
        self.progress_info = None
        self.proc = None
        self._kill_timer = None

    def is_running(self):
        with self.lock:
            return self.running

    def start(self, options):
        args = build_cli_args(options)
        command = [sys.executable, PHOCKUP_SCRIPT] + args
        kwargs = {
            'stdout': subprocess.PIPE,
            'stderr': subprocess.STDOUT,
            'stdin': subprocess.DEVNULL,
            'env': environment(),
        }
        if os.name == 'nt':
            kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

        with self.lock:
            if self.running:
                return None, 'Proces już trwa.'
            self.args = args
            self.lines = [{
                'kind': 'command',
                'text': '$ ' + format_command(args),
            }]
            self.running = True
            self.returncode = None
            self.progress = ''
            self.progress_info = None
            self._kill_timer = None
            try:
                proc = subprocess.Popen(command, **kwargs)
            except OSError as exc:
                self.running = False
                self.returncode = -1
                self.lines.append({
                    'kind': 'error',
                    'text': f'✗ Nie udało się uruchomić phockup: {exc}',
                })
                return None, f'Nie udało się uruchomić phockup: {exc}'
            self.proc = proc

        worker = threading.Thread(
            target=self._stream_process, args=(proc,), daemon=True
        )
        worker.start()
        return args, None

    def _append_locked(self, kind, text):
        self.lines.append({'kind': kind, 'text': text})

    def _stream_process(self, proc):
        stream = proc.stdout
        decoder = codecs.getincrementaldecoder('utf-8')('replace')
        buffer = ''
        fd = stream.fileno()
        try:
            while True:
                chunk = os.read(fd, 4096)
                eof = not chunk
                if chunk:
                    buffer += decoder.decode(chunk)
                else:
                    buffer += decoder.decode(b'', final=True)

                while buffer:
                    idx_r = buffer.find('\r')
                    idx_n = buffer.find('\n')
                    candidates = [idx for idx in (idx_r, idx_n) if idx != -1]
                    if not candidates:
                        break
                    index = min(candidates)
                    if buffer[index] == '\r':
                        if index == len(buffer) - 1 and not eof:
                            break
                        if index + 1 < len(buffer) and buffer[index + 1] == '\n':
                            terminator_length = 2
                            kind = 'line'
                        else:
                            terminator_length = 1
                            kind = 'progress'
                    else:
                        terminator_length = 1
                        kind = 'line'
                    line = buffer[:index]
                    buffer = buffer[index + terminator_length:]
                    if kind == 'progress':
                        text = line.strip()
                        if text:
                            with self.lock:
                                self.progress = text[:500]
                                self.progress_info = progress_details(text)
                    else:
                        with self.lock:
                            self._append_locked(classify_line(line), line)

                if eof:
                    if buffer:
                        with self.lock:
                            self._append_locked(classify_line(buffer), buffer)
                    break
        except (OSError, ValueError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

        returncode = proc.wait()
        with self.lock:
            timer = self._kill_timer
            self._kill_timer = None
            self.proc = None
            self.running = False
            self.returncode = returncode
            self.progress = ''
            self.progress_info = None
            self._append_locked('line', '')
            if returncode == 0:
                self._append_locked('muted', '✓ Zakończono pomyślnie.')
            else:
                self._append_locked(
                    'error', f'✗ Proces zakończył się kodem {returncode}.'
                )
        if timer is not None:
            timer.cancel()

    def stop(self):
        with self.lock:
            proc = self.proc
            if not self.running or proc is None or proc.poll() is not None:
                return False
            self.progress = 'Zatrzymywanie procesu…'
            self.progress_info = None
            self._append_locked('warning', 'Wysyłanie sygnału zatrzymania…')
        try:
            proc.terminate()
        except OSError:
            pass

        def force_kill():
            with self.lock:
                self._kill_timer = None
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass

        timer = threading.Timer(4.0, force_kill)
        timer.daemon = True
        with self.lock:
            if self.running and self.proc is proc:
                self._kill_timer = timer
        timer.start()
        return True

    def poll(self, offset):
        with self.lock:
            total = len(self.lines)
            try:
                offset = int(offset)
            except (TypeError, ValueError):
                offset = 0
            if offset < 0 or offset > total:
                offset = 0
            return {
                'lines': self.lines[offset:],
                'next_offset': total,
                'running': self.running,
                'returncode': self.returncode,
                'progress': self.progress,
                'progress_info': self.progress_info,
            }

    def shutdown(self):
        with self.lock:
            proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass


class GUIRequestHandler(BaseHTTPRequestHandler):
    server_version = 'PhockupGUI/1.0'

    def log_message(self, fmt, *args):
        return

    @property
    def job(self):
        return self.server.job

    def _send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, filename, content_type):
        path = os.path.join(STATIC_DIR, filename)
        try:
            with open(path, 'rb') as handle:
                data = handle.read()
        except OSError:
            self._send_json(404, {'error': 'Nie znaleziono pliku.'})
            return
        self.send_response(200)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        try:
            length = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            length = 0
        if length < 0 or length > 1_000_000:
            raise ValueError('Nieprawidłowy rozmiar żądania.')
        raw = self.rfile.read(length) if length else b'{}'
        try:
            data = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('Nieprawidłowy JSON.')
        if not isinstance(data, dict):
            raise ValueError('Oczekiwano obiektu JSON.')
        return data

    def _state_payload(self):
        return {
            'version': read_version(),
            'dependencies': dependency_status(),
            'defaults': load_saved_settings(),
            'builtin_defaults': DEFAULT_OPTIONS,
            'settings_path': settings_path(),
            'has_saved_settings': os.path.isfile(settings_path()),
            'date_presets': DATE_FORMAT_PRESETS,
            'regex_example': REGEX_EXAMPLE,
            'home': os.path.expanduser('~'),
        }

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path in STATIC_ROUTES:
            filename, content_type = STATIC_ROUTES[path]
            self._send_file(filename, content_type)
            return
        if path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return
        if path == '/api/state':
            self._send_json(200, self._state_payload())
            return
        if path == '/api/drives':
            self._send_json(200, {'drives': list_drives()})
            return
        if path == '/api/browse':
            query = parse_qs(parsed.query)
            raw_path = query.get('path', [''])[0]
            listing = list_directory(raw_path)
            drives = list_drives()
            listing['drives'] = drives
            listing['drive'] = current_drive(listing.get('path', ''), drives)
            self._send_json(200, listing)
            return
        if path == '/api/poll':
            query = parse_qs(parsed.query)
            offset = query.get('offset', ['0'])[0]
            self._send_json(200, self.job.poll(offset))
            return
        self._send_json(404, {'error': 'Nie znaleziono.'})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
        except ValueError as exc:
            self._send_json(400, {'error': str(exc)})
            return

        if path == '/api/validate':
            options = body.get('options')
            if not isinstance(options, dict):
                self._send_json(400, {'error': 'Brak opcji.'})
                return
            errors = validation_errors(options)
            args = build_cli_args(options)
            self._send_json(200, {
                'errors': errors,
                'command': format_command(args),
                'args': args,
                'date_example': date_format_example(options.get('date_format', '')),
                'dependencies': dependency_status(),
                'can_run': not errors,
            })
            return

        if path == '/api/run':
            options = body.get('options')
            if not isinstance(options, dict):
                self._send_json(400, {'error': 'Brak opcji.'})
                return
            errors = validation_errors(options)
            if errors:
                self._send_json(400, {'errors': errors})
                return
            if (
                str(options.get('mode', '')).lower() == 'move'
                and not options.get('dry_run')
                and not body.get('confirmed')
            ):
                warnings = [
                    'Pliki zostaną przeniesione i usunięte z folderu źródłowego.'
                ]
                if options.get('movedel'):
                    warnings.append(
                        'Duplikaty znalezione w źródle zostaną trwale usunięte '
                        '(--movedel).'
                    )
                if options.get('rmdirs'):
                    warnings.append(
                        'Puste foldery źródłowe zostaną usunięte (--rmdirs).'
                    )
                self._send_json(409, {
                    'needs_confirmation': True,
                    'warnings': warnings,
                })
                return
            args, error = self.job.start(options)
            if error:
                self._send_json(409, {'error': error})
                return
            self._send_json(200, {
                'started': True,
                'command': format_command(args),
            })
            return

        if path == '/api/stop':
            self._send_json(200, {'stopped': self.job.stop()})
            return

        if path == '/api/install-exiftool':
            try:
                result = install_exiftool()
            except Exception as exc:
                self._send_json(500, {
                    'error': str(exc) or 'Nie udało się pobrać exiftool.'
                })
                return
            self._send_json(200, result)
            return

        if path == '/api/install-tqdm':
            try:
                result = install_tqdm()
            except Exception as exc:
                self._send_json(500, {
                    'error': str(exc) or 'Nie udało się zainstalować tqdm.'
                })
                return
            self._send_json(200, result)
            return

        if path == '/api/save-defaults':
            settings = body.get('settings')
            if not isinstance(settings, dict):
                self._send_json(400, {'error': 'Brak ustawień do zapisania.'})
                return
            try:
                saved, saved_path = save_saved_settings(settings)
            except OSError as exc:
                self._send_json(500, {
                    'error': f'Nie udało się zapisać ustawień: {exc}'
                })
                return
            self._send_json(200, {
                'ok': True,
                'defaults': saved,
                'settings_path': saved_path,
                'has_saved_settings': True,
            })
            return

        if path == '/api/clear-defaults':
            try:
                clear_saved_settings()
            except RuntimeError as exc:
                self._send_json(500, {'error': str(exc)})
                return
            self._send_json(200, {
                'ok': True,
                'defaults': dict(DEFAULT_OPTIONS),
                'settings_path': settings_path(),
                'has_saved_settings': False,
            })
            return

        if path == '/api/mkdir':
            try:
                created = make_directory(body.get('parent'), body.get('name'))
            except (ValueError, OSError) as exc:
                self._send_json(400, {'error': str(exc)})
                return
            self._send_json(200, {'path': created})
            return

        self._send_json(404, {'error': 'Nie znaleziono.'})


def create_server(host='127.0.0.1', port=0):
    server = ThreadingHTTPServer((host, port), GUIRequestHandler)
    server.daemon_threads = True
    server.job = JobManager()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Uruchamia lokalny interfejs graficzny phockup w przeglądarce.'
    )
    parser.add_argument(
        '--host',
        default='127.0.0.1',
        help='Adres nasłuchiwania (domyślnie tylko lokalnie: 127.0.0.1).',
    )
    parser.add_argument(
        '--port',
        type=int,
        default=0,
        help='Port serwera (domyślnie losowy wolny port).',
    )
    parser.add_argument(
        '--no-browser',
        action='store_true',
        help='Nie otwieraj automatycznie przeglądarki.',
    )
    args = parser.parse_args(argv)

    server = create_server(args.host, args.port)
    bound_host, bound_port = server.server_address[:2]
    display_host = '127.0.0.1' if bound_host in ('0.0.0.0', '::') else bound_host
    url = f'http://{display_host}:{bound_port}/'

    print(f'Phockup GUI: {url}', flush=True)
    print('Zamknij to okno (Ctrl+C), aby zatrzymać serwer.', flush=True)

    if not args.no_browser:
        timer = threading.Timer(0.3, webbrowser.open, args=[url])
        timer.daemon = True
        timer.start()

    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print('\nZamykanie Phockup GUI...', flush=True)
    finally:
        server.job.shutdown()
        server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
