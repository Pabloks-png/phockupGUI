"""Pure helpers shared by the graphical interface and its tests.

The functions in this module translate a dictionary of GUI options into
command-line arguments for ``phockup.py`` without importing any GUI toolkit.
"""
import os
import re
import shlex
import subprocess
from datetime import datetime

from src.date import Date

DEFAULT_NO_DATE_DIR = 'unknown'
DEFAULT_MAX_CONCURRENCY = 1
MAX_CONCURRENCY = 254
MAX_DEPTH = 254

DATE_FORMAT_PRESETS = [
    'YYYY/MM/DD',
    'YYYY/MM',
    'YYYY/M/DD',
    'YYYY/m/DD',
    'YY/m-DD',
    'YYYY/U',
    'YYYY/W',
]

REGEX_EXAMPLE = (
    r'(?P<day>\d{2})\.(?P<month>\d{2})\.(?P<year>\d{4})'
    r'[_-]?(?P<hour>\d{2})\.(?P<minute>\d{2})\.(?P<second>\d{2})'
)

DEFAULT_OPTIONS = {
    'input_dir': '',
    'output_dir': '',
    'date_format': 'YYYY/MM/DD',
    'mode': 'copy',
    'original_names': False,
    'timestamp': False,
    'dry_run': False,
    'file_type': 'all',
    'from_date': '',
    'to_date': '',
    'regex': '',
    'date_field': '',
    'no_date_dir': DEFAULT_NO_DATE_DIR,
    'skip_unknown': False,
    'movedel': False,
    'rmdirs': False,
    'output_prefix': '',
    'output_suffix': '',
    'max_concurrency': '1',
    'maxdepth_enabled': False,
    'maxdepth': '0',
    'verbosity': 'normal',
    'log': '',
}

VERBOSITY_FLAGS = {
    'debug': '--debug',
    'quiet': '--quiet',
    'progress': '--progress',
}

MODE_FLAGS = {
    'move': '--move',
    'link': '--link',
}

FILE_TYPE_FLAGS = {
    'image': 'image',
    'video': 'video',
}


def _text(options, key):
    value = options.get(key)
    if value is None:
        return ''
    return str(value).strip()


def _optional_int(options, key):
    value = options.get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    value = str(value).strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def build_cli_args(options):
    """Return the list of command-line arguments for phockup.py.

    The input and output directories are positional arguments. Everything
    else is only added when it differs from the CLI defaults, which keeps
    the preview short and readable.
    """
    input_dir = _text(options, 'input_dir')
    output_dir = _text(options, 'output_dir')

    flags = []
    date_format = _text(options, 'date_format')
    if date_format:
        flags += ['--date', date_format]

    mode = _text(options, 'mode').lower()
    mode_flag = MODE_FLAGS.get(mode)
    if mode_flag:
        flags.append(mode_flag)

    if options.get('original_names'):
        flags.append('--original-names')
    if options.get('timestamp'):
        flags.append('--timestamp')
    if options.get('dry_run'):
        flags.append('--dry-run')

    max_concurrency = _optional_int(options, 'max_concurrency')
    if max_concurrency is not None and max_concurrency != DEFAULT_MAX_CONCURRENCY:
        flags += ['--max-concurrency', str(max_concurrency)]

    max_depth = _optional_int(options, 'maxdepth')
    if max_depth is not None and max_depth >= 0:
        flags += ['--maxdepth', str(max_depth)]

    regex = _text(options, 'regex')
    if regex:
        flags += ['--regex', regex]

    date_field = _text(options, 'date_field')
    if date_field:
        flags += ['--date-field', date_field]

    verbosity = _text(options, 'verbosity').lower()
    verbosity_flag = VERBOSITY_FLAGS.get(verbosity)
    if verbosity_flag:
        flags.append(verbosity_flag)

    log_path = _text(options, 'log')
    if log_path:
        flags += ['--log', log_path]

    file_type = _text(options, 'file_type').lower()
    if file_type in FILE_TYPE_FLAGS:
        flags += ['--file-type', FILE_TYPE_FLAGS[file_type]]

    no_date_dir = _text(options, 'no_date_dir')
    if no_date_dir and no_date_dir != DEFAULT_NO_DATE_DIR:
        flags += ['--no-date-dir', no_date_dir]

    skip_unknown = bool(options.get('skip_unknown'))
    if skip_unknown:
        flags.append('--skip-unknown')

    # --movedel is only meaningful together with --move and --skip-unknown,
    # --rmdirs only together with --move. Never pass them in other
    # combinations, even if a stale value is present in the options.
    if mode == 'move' and skip_unknown and options.get('movedel'):
        flags.append('--movedel')
    if mode == 'move' and options.get('rmdirs'):
        flags.append('--rmdirs')

    output_prefix = _text(options, 'output_prefix')
    if output_prefix:
        flags += ['--output_prefix', output_prefix]

    output_suffix = _text(options, 'output_suffix')
    if output_suffix:
        flags += ['--output_suffix', output_suffix]

    from_date = _text(options, 'from_date')
    if from_date:
        flags += ['--from-date', from_date]

    to_date = _text(options, 'to_date')
    if to_date:
        flags += ['--to-date', to_date]

    positionals = [input_dir, output_dir]
    if any(path.startswith('-') for path in positionals if path):
        # Keep paths that start with a dash from being parsed as options.
        return flags + ['--'] + positionals
    return positionals + flags


def _validate_date(value, label):
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', value):
        return f'{label} musi mieć format YYYY-MM-DD.'
    try:
        datetime.strptime(value, '%Y-%m-%d')
    except ValueError:
        return f'{label} nie jest poprawną datą.'
    return None


def validate_options(options):
    """Return a list of human readable validation errors (empty if valid)."""
    errors = []

    input_dir = _text(options, 'input_dir')
    output_dir = _text(options, 'output_dir')

    if not input_dir:
        errors.append('Wybierz folder źródłowy (INPUTDIR).')
    else:
        expanded_input = os.path.expanduser(input_dir)
        if not os.path.exists(expanded_input):
            errors.append(f'Folder źródłowy nie istnieje: {input_dir}')
        elif not os.path.isdir(expanded_input):
            errors.append(f'Ścieżka źródłowa nie jest folderem: {input_dir}')

    if not output_dir:
        errors.append('Wybierz folder docelowy (OUTPUTDIR).')
    elif input_dir and os.path.abspath(os.path.expanduser(input_dir)) == os.path.abspath(
        os.path.expanduser(output_dir)
    ):
        errors.append('Folder docelowy musi różnić się od folderu źródłowego.')

    regex = _text(options, 'regex')
    if regex:
        try:
            re.compile(regex)
        except re.error as exc:
            errors.append(f'Niepoprawny wyraz regularny (--regex): {exc}')

    max_concurrency = _text(options, 'max_concurrency')
    if max_concurrency:
        try:
            value = int(max_concurrency)
        except ValueError:
            errors.append('Maks. współbieżność musi być liczbą całkowitą.')
        else:
            if not 1 <= value <= MAX_CONCURRENCY:
                errors.append(f'Maks. współbieżność musi być w zakresie 1–{MAX_CONCURRENCY}.')

    max_depth = _text(options, 'maxdepth')
    if max_depth:
        try:
            value = int(max_depth)
        except ValueError:
            errors.append('Maks. głębokość musi być liczbą całkowitą.')
        else:
            if not 0 <= value <= MAX_DEPTH:
                errors.append(f'Maks. głębokość musi być w zakresie 0–{MAX_DEPTH}.')

    from_date = _text(options, 'from_date')
    to_date = _text(options, 'to_date')
    if from_date:
        error = _validate_date(from_date, 'Data początkowa')
        if error:
            errors.append(error)
    if to_date:
        error = _validate_date(to_date, 'Data końcowa')
        if error:
            errors.append(error)
    if not errors and from_date and to_date:
        if datetime.strptime(from_date, '%Y-%m-%d') > datetime.strptime(to_date, '%Y-%m-%d'):
            errors.append('Data początkowa nie może być późniejsza niż data końcowa.')

    mode = _text(options, 'mode').lower()
    if options.get('movedel'):
        if mode != 'move':
            errors.append('Opcja --movedel wymaga trybu przenoszenia (--move).')
        elif not options.get('skip_unknown'):
            errors.append('Opcja --movedel wymaga zaznaczenia --skip-unknown.')
    if options.get('rmdirs') and mode != 'move':
        errors.append('Opcja --rmdirs wymaga trybu przenoszenia (--move).')

    return errors


def format_command(args, program='phockup'):
    """Format a command for display/copying in the GUI."""
    command = [program] + list(args)
    if os.name == 'nt':
        return subprocess.list2cmdline(command)
    return shlex.join(command)


def date_format_example(date_format, sample=None):
    """Show how a date format token string looks for a sample date."""
    if sample is None:
        sample = datetime(2011, 7, 17, 12, 34, 56)
    value = _text({'date_format': date_format}, 'date_format')
    if not value:
        return 'domyślnie: ' + sample.strftime(Date.parse('YYYY/MM/DD'))
    try:
        return sample.strftime(Date.parse(value))
    except (ValueError, TypeError):
        return '—'
