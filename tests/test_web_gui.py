import io
import json
import os
import re
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pytest

from src.gui_options import DEFAULT_OPTIONS
from src.web_gui import (create_server, current_drive, list_directory,
                         list_drives, make_directory)

pytestmark = pytest.mark.enable_socket


@pytest.fixture
def api(tmp_path, monkeypatch):
    from src import web_gui

    monkeypatch.setattr(
        web_gui, 'settings_path', lambda: str(tmp_path / 'settings.json')
    )
    server = create_server(port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{port}'

    def get(path):
        with urllib.request.urlopen(base + path) as response:
            return response.status, response.read().decode('utf-8')

    def post(path, payload):
        data = json.dumps(payload).encode('utf-8')
        request = urllib.request.Request(
            base + path,
            data=data,
            headers={'Content-Type': 'application/json'},
        )
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    try:
        yield get, post, server
    finally:
        server.job.shutdown()
        server.shutdown()
        server.server_close()


def test_static_files_and_state(api):
    get, _post, _server = api

    status, html = get('/')
    assert status == 200
    assert 'Phockup' in html
    assert 'id="command-preview"' in html

    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), 'Duplicate HTML ids found'
    assert 'id="log-output"' in html and 'id="log"' in html
    assert 'id="browser-drive"' in html
    assert 'id="progress-panel"' in html and 'id="progress-fill"' in html

    status, script = get('/app.js')
    assert status == 200
    assert '/api/validate' in script
    assert 'progress_info' in script

    status, css = get('/styles.css')
    assert status == 200
    assert '--accent' in css

    status, state_text = get('/api/state')
    state = json.loads(state_text)
    assert status == 200
    assert state['version']
    assert state['date_presets'][0] == 'YYYY/MM/DD'
    assert 'max_concurrency' in state['defaults']
    assert state['regex_example']


def test_progress_details_adds_folder_and_description():
    from src.web_gui import progress_details

    line = (
        "Progressing: 'C:\\Users\\Pabloks\\Downloads\\DCIM' : "
        "22%|##2 | 80/361 [00:58<03:41, 1.27file/s]"
    )
    info = progress_details(line)
    assert info is not None
    assert info['percent'] == 22
    assert info['current'] == 80
    assert info['total'] == 361
    assert info['elapsed'] == '00:58'
    assert info['remaining'] == '03:41'
    assert info['rate'] == '1.27file/s'
    assert info['folder'] == 'C:\\Users\\Pabloks\\Downloads\\DCIM'
    assert info['description'] == 'Postęp sortowania'

    assert progress_details('zwykły tekst') is None
    assert progress_details('') is None


def test_poll_includes_structured_progress():
    from src.web_gui import JobManager

    job = JobManager()
    job.progress = (
        "Progressing: '/photos' : 50%|##### | 5/10 [00:01<00:01, 4.00file/s]"
    )
    job.progress_info = {
        'percent': 50,
        'current': 5,
        'total': 10,
        'rate': '4.00file/s',
    }
    result = job.poll(0)
    assert result['progress_info']['percent'] == 50
    assert result['progress'] == job.progress


def test_validate_endpoint(api, tmp_path):
    _get, post, _server = api
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    options = dict(
        DEFAULT_OPTIONS,
        input_dir=str(input_dir),
        output_dir=str(tmp_path / 'out'),
        maxdepth='',
        mode='move',
        skip_unknown=True,
        movedel=True,
        rmdirs=True,
    )

    status, result = post('/api/validate', {'options': options})
    assert status == 200
    assert result['errors'] == []
    assert result['can_run'] is True
    for flag in ('--move', '--skip-unknown', '--movedel', '--rmdirs'):
        assert flag in result['args']
    assert '--maxdepth' not in result['args']
    assert result['date_example'] == '2011/07/17'

    status, result = post('/api/validate', {
        'options': {**options, 'from_date': '2017-01-03', 'to_date': '2017-01-02'}
    })
    assert status == 200
    assert result['errors']
    assert result['can_run'] is False


def test_browse_and_mkdir_endpoints(api, tmp_path):
    get, post, _server = api
    folder = tmp_path / 'photos'
    folder.mkdir()
    (folder / 'nested').mkdir()

    query = urllib.parse.quote(str(folder))
    status, body = get(f'/api/browse?path={query}')
    listing = json.loads(body)
    assert status == 200
    assert listing['ok'] is True
    assert [entry['name'] for entry in listing['entries']] == ['nested']
    assert listing['parent'] == str(tmp_path)

    status, result = post('/api/mkdir', {
        'parent': str(folder),
        'name': 'sorted',
    })
    assert status == 200
    assert os.path.isdir(result['path'])

    status, result = post('/api/mkdir', {
        'parent': str(folder),
        'name': '../escape',
    })
    assert status == 400
    assert 'error' in result


def test_parse_progress_line_extracts_tqdm_fields():
    from src.web_gui import parse_progress_line

    info = parse_progress_line(
        "Progressing: '/Users/pabloks/Downloads/DCIM' :  44%|"
        "\u2588\u2588\u2588\u2588\u2588\u2588\u2588          | "
        "298/682 [00:28<00:36, 8.10file/s]"
    )
    assert info == {
        'percent': 44,
        'current': 298,
        'total': 682,
        'elapsed': '00:28',
        'remaining': '00:36',
        'rate': '8.10file/s',
    }

    info = parse_progress_line(
        "Progressing: '/photos' : 100%|##########| "
        "1,234/1,234 [00:05<00:00, 10.0file/s]"
    )
    assert info['percent'] == 100
    assert info['current'] == 1234
    assert info['total'] == 1234
    assert parse_progress_line('Zatrzymywanie procesu\u2026') is None


def test_tqdm_is_only_required_for_progress(monkeypatch, tmp_path):
    from src import web_gui

    monkeypatch.setattr(
        web_gui, 'dependency_status', lambda: {'exiftool': True, 'tqdm': False}
    )
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    options = dict(
        DEFAULT_OPTIONS,
        input_dir=str(input_dir),
        output_dir=str(tmp_path / 'out'),
        maxdepth='',
    )
    assert web_gui.validation_errors(options) == []
    assert web_gui.validation_errors({**options, 'verbosity': 'progress'})


def test_drives_endpoint_and_browse_include_drives(api, monkeypatch, tmp_path):
    from src import web_gui

    get, _post, _server = api
    folder = tmp_path / 'photos'
    folder.mkdir()
    if os.name == 'nt':
        drive_root = os.path.splitdrive(str(folder))[0] + os.sep
    else:
        drive_root = os.path.abspath(os.sep)
    fake_drives = [{
        'path': drive_root,
        'name': 'Dysk testowy',
        'label': 'Test',
        'kind': 'Lokalny',
    }]
    monkeypatch.setattr(web_gui, 'list_drives', lambda: fake_drives)

    status, body = get('/api/drives')
    assert status == 200
    assert json.loads(body)['drives'] == fake_drives

    query = urllib.parse.quote(str(folder))
    status, body = get(f'/api/browse?path={query}')
    listing = json.loads(body)
    assert status == 200
    assert listing['drives'] == fake_drives
    assert listing['drive'] == drive_root
    assert current_drive(str(folder), fake_drives) == drive_root


def test_list_drives_returns_browsable_roots():
    drives = list_drives()
    assert drives
    for drive in drives:
        assert drive['path']
        assert drive['name']


def test_list_directory_accepts_windows_drive_root(tmp_path):
    if os.name != 'nt':
        pytest.skip('Windows drive roots only')
    drive = os.path.splitdrive(str(tmp_path))[0]
    listing = list_directory(drive)
    assert listing['ok'] is True
    assert listing['path'].lower() == (drive + os.sep).lower()


def test_list_directory_missing_and_make_directory_validation(tmp_path):
    missing = list_directory(str(tmp_path / 'missing'))
    assert missing['ok'] is False
    assert missing['error']

    with pytest.raises(ValueError):
        make_directory(str(tmp_path), '')
    with pytest.raises(ValueError):
        make_directory(str(tmp_path), 'a/b')
    with pytest.raises(ValueError):
        make_directory(str(tmp_path / 'missing'), 'new')


def test_run_dry_run_streams_output(api, tmp_path):
    get, post, _server = api
    input_dir = os.path.join(os.path.dirname(__file__), 'input')
    output_dir = tmp_path / 'out'
    options = dict(
        DEFAULT_OPTIONS,
        input_dir=input_dir,
        output_dir=str(output_dir),
        maxdepth='',
        dry_run=True,
    )

    status, result = post('/api/run', {'options': options, 'confirmed': False})
    assert status == 200
    assert result['started'] is True

    offset = 0
    collected = []
    returncode = None
    deadline = time.time() + 30
    while time.time() < deadline:
        status, poll_text = get(f'/api/poll?offset={offset}')
        poll = json.loads(poll_text)
        assert status == 200
        collected.extend(poll['lines'])
        offset = poll['next_offset']
        if not poll['running']:
            returncode = poll['returncode']
            break
        time.sleep(0.05)

    assert returncode == 0
    texts = [line['text'] for line in collected]
    assert texts[0].startswith('$ phockup ')
    assert '--dry-run' in texts[0]
    assert any('Zakończono pomyślnie' in text for text in texts)
    assert not output_dir.exists()


def test_move_requires_confirmation(api, tmp_path):
    _get, post, server = api
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    options = dict(
        DEFAULT_OPTIONS,
        input_dir=str(input_dir),
        output_dir=str(tmp_path / 'out'),
        maxdepth='',
        mode='move',
    )

    status, result = post('/api/run', {'options': options, 'confirmed': False})
    assert status == 409
    assert result['needs_confirmation'] is True
    assert result['warnings']
    assert server.job.is_running() is False


def test_settings_roundtrip_and_sanitization(monkeypatch, tmp_path):
    from src import web_gui
    from src.gui_options import DEFAULT_OPTIONS

    path = tmp_path / 'nested' / 'settings.json'
    monkeypatch.setattr(web_gui, 'settings_path', lambda: str(path))

    assert web_gui.load_saved_settings() == DEFAULT_OPTIONS
    saved, saved_path = web_gui.save_saved_settings({
        'mode': 'move',
        'date_format': 'YYYY/MM',
        'original_names': True,
        'timestamp': 'false',
        'skip_unknown': 'true',
        'file_type': 'video',
        'verbosity': 'debug',
        'max_concurrency': 4,
        'maxdepth_enabled': True,
        'maxdepth': 2,
        'unknown_key': 'ignored',
    })
    assert saved_path == str(path)
    assert path.is_file()
    assert saved['mode'] == 'move'
    assert saved['date_format'] == 'YYYY/MM'
    assert saved['original_names'] is True
    assert saved['timestamp'] is False
    assert saved['skip_unknown'] is True
    assert saved['file_type'] == 'video'
    assert saved['verbosity'] == 'debug'
    assert saved['max_concurrency'] == '4'
    assert saved['maxdepth_enabled'] is True
    assert saved['maxdepth'] == '2'
    assert 'unknown_key' not in saved

    loaded = web_gui.load_saved_settings()
    assert loaded == saved

    bad, _ = web_gui.save_saved_settings({
        'mode': 'bogus',
        'file_type': 'bogus',
        'verbosity': 'bogus',
    })
    assert bad['mode'] == 'copy'
    assert bad['file_type'] == 'all'
    assert bad['verbosity'] == 'normal'

    path.write_text('{not valid json', encoding='utf-8')
    assert web_gui.load_saved_settings() == DEFAULT_OPTIONS

    web_gui.clear_saved_settings()
    assert not path.exists()
    assert web_gui.load_saved_settings() == DEFAULT_OPTIONS


def test_save_and_clear_defaults_api(api, monkeypatch, tmp_path):
    get, post, _server = api
    from src import web_gui
    from src.gui_options import DEFAULT_OPTIONS

    path = tmp_path / 'settings.json'
    monkeypatch.setattr(web_gui, 'settings_path', lambda: str(path))

    settings = dict(
        DEFAULT_OPTIONS,
        date_format='YYYY/MM',
        mode='move',
        original_names=True,
        maxdepth_enabled=True,
        maxdepth='2',
    )
    status, result = post('/api/save-defaults', {'settings': settings})
    assert status == 200
    assert result['ok'] is True
    assert result['has_saved_settings'] is True
    assert result['defaults']['date_format'] == 'YYYY/MM'
    assert result['defaults']['maxdepth_enabled'] is True
    assert path.is_file()

    status, state_text = get('/api/state')
    state = json.loads(state_text)
    assert state['has_saved_settings'] is True
    assert state['defaults']['date_format'] == 'YYYY/MM'
    assert state['defaults']['mode'] == 'move'

    status, result = post('/api/clear-defaults', {})
    assert status == 200
    assert result['has_saved_settings'] is False
    assert result['defaults'] == DEFAULT_OPTIONS
    assert not path.exists()

    status, state_text = get('/api/state')
    state = json.loads(state_text)
    assert state['has_saved_settings'] is False
    assert state['defaults'] == DEFAULT_OPTIONS

    status, result = post('/api/save-defaults', {})
    assert status == 400
    assert 'error' in result


def test_bundled_exiftool_is_preferred_over_path(monkeypatch, tmp_path):
    if os.name == 'nt':
        pytest.skip('POSIX executable permissions test')
    from src import web_gui

    tools = tmp_path / 'tools'
    executable = tools / 'exiftool' / 'exiftool'
    executable.parent.mkdir(parents=True)
    executable.write_text('#!/bin/sh\necho 13.99\n', encoding='utf-8')
    executable.chmod(0o755)
    monkeypatch.setattr(web_gui, 'tools_dir', lambda: str(tools))

    assert web_gui.bundled_exiftool_path() == str(executable)
    deps = web_gui.dependency_status()
    assert deps['exiftool'] is True
    assert deps['exiftool_path'] == str(executable)
    assert deps['tools_dir'] == str(tools)
    env_path = web_gui.environment()['PATH'].split(os.pathsep)
    assert env_path[0] == str(executable.parent)


def test_safe_extract_rejects_path_traversal(tmp_path):
    from src.web_gui import safe_extract_tar, safe_extract_zip

    tar_path = tmp_path / 'bad.tar.gz'
    with tarfile.open(tar_path, 'w:gz') as archive:
        data = b'evil'
        info = tarfile.TarInfo('../evil.txt')
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    with pytest.raises(RuntimeError, match='niebezpieczną'):
        safe_extract_tar(str(tar_path), str(tmp_path / 'tar-dest'))

    zip_path = tmp_path / 'bad.zip'
    with zipfile.ZipFile(zip_path, 'w') as archive:
        archive.writestr('../evil.txt', 'evil')
    with pytest.raises(RuntimeError, match='niebezpieczną'):
        safe_extract_zip(str(zip_path), str(tmp_path / 'zip-dest'))


def test_install_exiftool_downloads_and_extracts(monkeypatch, tmp_path):
    if os.name == 'nt':
        pytest.skip('POSIX test archive uses a shell script')
    from src import web_gui

    tools = tmp_path / 'tools'
    monkeypatch.setattr(web_gui, 'tools_dir', lambda: str(tools))
    monkeypatch.setattr(web_gui, 'latest_exiftool_version', lambda: '13.99')

    def fake_download(_url, destination):
        script = b'#!/bin/sh\necho 13.99\n'
        library = b'# Image::ExifTool'
        with tarfile.open(destination, 'w:gz') as archive:
            info = tarfile.TarInfo('Image-ExifTool-13.99/exiftool')
            info.size = len(script)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(script))
            lib_info = tarfile.TarInfo(
                'Image-ExifTool-13.99/lib/Image/ExifTool.pm'
            )
            lib_info.size = len(library)
            archive.addfile(lib_info, io.BytesIO(library))

    monkeypatch.setattr(web_gui, 'download_file', fake_download)

    result = web_gui.install_exiftool()
    assert result['ok'] is True
    assert result['version'] == '13.99'
    assert os.path.isfile(result['path'])
    assert os.access(result['path'], os.X_OK)
    assert web_gui.bundled_exiftool_path() == result['path']
    assert os.path.isfile(
        os.path.join(
            str(tools), 'exiftool', 'lib', 'Image', 'ExifTool.pm'
        )
    )
    assert any('Zweryfikowano exiftool 13.99' in line for line in result['details'])


def test_install_tqdm_into_tools_folder(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from src import web_gui

    tools = tmp_path / 'tools'
    monkeypatch.setattr(web_gui, 'tools_dir', lambda: str(tools))

    def fake_run(command, **_kwargs):
        if '--target' in command:
            target = command[command.index('--target') + 1]
            package = os.path.join(target, 'tqdm')
            os.makedirs(package, exist_ok=True)
            with open(os.path.join(package, '__init__.py'), 'w', encoding='utf-8') as handle:
                handle.write("__version__ = '4.66.1'\n")
            return SimpleNamespace(returncode=0, stdout='Successfully installed tqdm', stderr='')
        assert command[1:3] == ['-c', 'import tqdm; print(tqdm.__version__)']
        return SimpleNamespace(returncode=0, stdout='4.66.1\n', stderr='')

    monkeypatch.setattr(web_gui.subprocess, 'run', fake_run)
    result = web_gui.install_tqdm()
    assert result['ok'] is True
    assert result['version'] == '4.66.1'
    assert os.path.isdir(os.path.join(str(tools), 'python', 'tqdm'))
    assert result['dependencies']['tqdm'] is True
    assert result['dependencies']['tqdm_path'] == os.path.join(
        str(tools), 'python', 'tqdm'
    )
    env = web_gui.environment()
    assert env['PYTHONPATH'].split(os.pathsep)[0] == os.path.join(
        str(tools), 'python'
    )


def test_tqdm_requirement_reads_requirements_file():
    from src.web_gui import tqdm_requirement

    assert tqdm_requirement().startswith('tqdm==')


def test_install_tqdm_endpoint_reports_errors(monkeypatch, api):
    _get, post, _server = api
    from src import web_gui

    def fail():
        raise RuntimeError('Brak pip w tym Pythonie.')

    monkeypatch.setattr(web_gui, 'install_tqdm', fail)
    status, result = post('/api/install-tqdm', {})
    assert status == 500
    assert result['error'] == 'Brak pip w tym Pythonie.'


def test_install_endpoint_reports_errors(monkeypatch, api):
    _get, post, _server = api
    from src import web_gui

    def fail():
        raise RuntimeError('Brak połączenia z internetem.')

    monkeypatch.setattr(web_gui, 'install_exiftool', fail)
    status, result = post('/api/install-exiftool', {})
    assert status == 500
    assert result['error'] == 'Brak połączenia z internetem.'


def test_run_rejects_missing_input(api):
    _get, post, server = api
    status, result = post('/api/run', {
        'options': dict(DEFAULT_OPTIONS, maxdepth=''),
        'confirmed': True,
    })
    assert status == 400
    assert result['errors']
    assert server.job.is_running() is False
