import os
import re

from src.gui_options import (build_cli_args, date_format_example,
                             format_command, validate_options)


def test_build_cli_args_minimal():
    args = build_cli_args({'input_dir': '/in', 'output_dir': '/out'})
    assert args == ['/in', '/out']


def test_build_cli_args_all_options():
    options = {
        'input_dir': '/in',
        'output_dir': '/out',
        'date_format': 'YYYY/MM',
        'mode': 'move',
        'original_names': True,
        'timestamp': True,
        'dry_run': True,
        'max_concurrency': '4',
        'maxdepth': '2',
        'regex': r'(?P<year>\d{4})',
        'date_field': 'DateTimeOriginal CreateDate',
        'verbosity': 'debug',
        'log': '/tmp/phockup.log',
        'file_type': 'image',
        'no_date_dir': 'misc',
        'skip_unknown': True,
        'movedel': True,
        'rmdirs': True,
        'output_prefix': 'nikon',
        'output_suffix': '$HOSTNAME',
        'from_date': '2017-01-02',
        'to_date': '2017-01-03',
    }
    args = build_cli_args(options)

    assert args[:2] == ['/in', '/out']
    expected_pairs = [
        ('--date', 'YYYY/MM'),
        ('--max-concurrency', '4'),
        ('--maxdepth', '2'),
        ('--regex', r'(?P<year>\d{4})'),
        ('--date-field', 'DateTimeOriginal CreateDate'),
        ('--log', '/tmp/phockup.log'),
        ('--file-type', 'image'),
        ('--no-date-dir', 'misc'),
        ('--output_prefix', 'nikon'),
        ('--output_suffix', '$HOSTNAME'),
        ('--from-date', '2017-01-02'),
        ('--to-date', '2017-01-03'),
    ]
    for flag, value in expected_pairs:
        index = args.index(flag)
        assert args[index + 1] == value

    for flag in (
        '--move',
        '--original-names',
        '--timestamp',
        '--dry-run',
        '--skip-unknown',
        '--movedel',
        '--rmdirs',
        '--debug',
    ):
        assert flag in args


def test_build_cli_args_only_link_flag_for_link_mode():
    args = build_cli_args({'input_dir': 'in', 'output_dir': 'out', 'mode': 'link'})
    assert '--link' in args
    assert '--move' not in args


def test_defaults_are_omitted():
    args = build_cli_args({
        'input_dir': 'in',
        'output_dir': 'out',
        'mode': 'copy',
        'max_concurrency': '1',
        'no_date_dir': 'unknown',
        'verbosity': 'normal',
        'file_type': 'all',
        'date_format': '',
    })
    assert args == ['in', 'out']


def test_verbosity_flags_are_mutually_exclusive_mapping():
    for verbosity, flag in (
        ('debug', '--debug'),
        ('quiet', '--quiet'),
        ('progress', '--progress'),
    ):
        args = build_cli_args({
            'input_dir': 'in', 'output_dir': 'out', 'verbosity': verbosity
        })
        assert flag in args
        others = {'--debug', '--quiet', '--progress'} - {flag}
        assert not others.intersection(args)


def test_movedel_requires_move_and_skip_unknown():
    base = {'input_dir': 'in', 'output_dir': 'out', 'movedel': True}
    assert '--movedel' not in build_cli_args(base)
    assert '--movedel' not in build_cli_args({**base, 'skip_unknown': True})
    assert '--movedel' not in build_cli_args({**base, 'mode': 'move'})
    assert '--movedel' in build_cli_args({
        **base, 'mode': 'move', 'skip_unknown': True
    })


def test_rmdirs_requires_move():
    base = {'input_dir': 'in', 'output_dir': 'out', 'rmdirs': True}
    assert '--rmdirs' not in build_cli_args(base)
    assert '--rmdirs' not in build_cli_args({**base, 'mode': 'link'})
    assert '--rmdirs' in build_cli_args({**base, 'mode': 'move'})


def test_negative_maxdepth_is_ignored():
    args = build_cli_args({'input_dir': 'in', 'output_dir': 'out', 'maxdepth': '-1'})
    assert '--maxdepth' not in args


def test_positional_path_starting_with_dash_uses_separator():
    args = build_cli_args({
        'input_dir': '-weird', 'output_dir': 'out', 'dry_run': True
    })
    assert args == ['--dry-run', '--', '-weird', 'out']


def test_validate_options_minimal(tmp_path):
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    errors = validate_options({
        'input_dir': str(input_dir),
        'output_dir': str(tmp_path / 'out'),
    })
    assert errors == []


def test_validate_options_missing_paths():
    errors = validate_options({'input_dir': '', 'output_dir': ''})
    assert len(errors) == 2


def test_validate_options_nonexistent_input(tmp_path):
    errors = validate_options({
        'input_dir': str(tmp_path / 'missing'),
        'output_dir': str(tmp_path / 'out'),
    })
    assert any('nie istnieje' in error for error in errors)


def test_validate_options_same_input_and_output(tmp_path):
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    errors = validate_options({
        'input_dir': str(input_dir),
        'output_dir': str(input_dir),
    })
    assert any('różnić' in error for error in errors)


def test_validate_options_regex_and_numbers(tmp_path):
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    errors = validate_options({
        'input_dir': str(input_dir),
        'output_dir': str(tmp_path / 'out'),
        'regex': '(',
        'max_concurrency': '0',
        'maxdepth': '255',
    })
    joined = ' | '.join(errors)
    assert 'regularny' in joined
    assert 'współbieżność' in joined
    assert 'głębokość' in joined


def test_validate_options_date_range(tmp_path):
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    base = {'input_dir': str(input_dir), 'output_dir': str(tmp_path / 'out')}

    errors = validate_options({**base, 'from_date': '2017/01/02'})
    assert any('YYYY-MM-DD' in error for error in errors)

    errors = validate_options({
        **base, 'from_date': '2017-02-30'
    })
    assert any('poprawną datą' in error for error in errors)

    errors = validate_options({
        **base, 'from_date': '2017-01-03', 'to_date': '2017-01-02'
    })
    assert any('późniejsza' in error for error in errors)

    assert validate_options({
        **base, 'from_date': '2017-01-02', 'to_date': '2017-01-02'
    }) == []


def test_validate_options_invalid_dependent_flags(tmp_path):
    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    base = {'input_dir': str(input_dir), 'output_dir': str(tmp_path / 'out')}

    errors = validate_options({**base, 'movedel': True})
    assert errors

    errors = validate_options({
        **base, 'movedel': True, 'mode': 'move', 'skip_unknown': True
    })
    assert errors == []

    errors = validate_options({**base, 'rmdirs': True, 'mode': 'copy'})
    assert errors


def test_build_cli_args_matches_phockup_parser(tmp_path):
    from phockup import parse_args

    input_dir = tmp_path / 'in'
    input_dir.mkdir()
    options = {
        'input_dir': str(input_dir),
        'output_dir': str(tmp_path / 'out'),
        'date_format': 'YYYY/MM',
        'mode': 'move',
        'original_names': True,
        'timestamp': True,
        'dry_run': True,
        'max_concurrency': '3',
        'maxdepth': '1',
        'regex': r'.*[_-](?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})',
        'date_field': 'DateTimeOriginal CreateDate',
        'verbosity': 'progress',
        'log': str(tmp_path / 'log.txt'),
        'file_type': 'video',
        'no_date_dir': 'misc',
        'skip_unknown': True,
        'movedel': True,
        'rmdirs': True,
        'output_prefix': 'pre',
        'output_suffix': 'suf',
        'from_date': '2017-01-02',
        'to_date': '2017-01-03',
    }
    parsed = parse_args(build_cli_args(options))

    assert parsed.input_dir == str(input_dir)
    assert parsed.output_dir == str(tmp_path / 'out')
    assert parsed.move is True
    assert parsed.link is False
    assert parsed.original_names is True
    assert parsed.timestamp is True
    assert parsed.dry_run is True
    assert parsed.max_concurrency == 3
    assert parsed.maxdepth == 1
    assert parsed.regex.pattern == options['regex']
    assert parsed.date_field == options['date_field']
    assert parsed.progress is True
    assert parsed.log == options['log']
    assert parsed.file_type == 'video'
    assert parsed.no_date_dir == 'misc'
    assert parsed.skip_unknown is True
    assert parsed.movedel is True
    assert parsed.rmdirs is True
    assert parsed.output_prefix == 'pre'
    assert parsed.output_suffix == 'suf'
    assert parsed.from_date == '2017-01-02'
    assert parsed.to_date == '2017-01-03'


def test_format_command_quotes_arguments():
    command = format_command(['/in dir', '/out', '--regex', 'a b'])
    if os.name == 'nt':
        assert '/in dir' in command
    else:
        assert command == "phockup '/in dir' /out --regex 'a b'"


def test_date_format_example():
    assert date_format_example('YYYY/MM/DD') == '2011/07/17'
    assert date_format_example('YYYY/M/DD') == '2011/July/17'
    assert date_format_example('YYYY/m/DD') == '2011/Jul/17'
    assert date_format_example('YY/m-DD') == '11/Jul-17'
    assert date_format_example('YYYY/U') == '2011/29'
    assert date_format_example('YYYY/W') == '2011/28'
    assert date_format_example('') == 'domyślnie: 2011/07/17'
    assert re.match(r'^\d{4}/', date_format_example('YYYY/MM'))
