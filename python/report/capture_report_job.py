#!/usr/bin/env python3
"""Run the installed CaptureReport tool with a generated or existing site configuration."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile


CAPTURE_REPORT = Path('/usr/share/ablestack/CaptureReport.sh')


def run_report(config_file, output_directory, executable, operator=None):
    command = [str(executable), str(config_file), '--out', str(output_directory)]
    if operator is not None:
        command.append('--operator=' + operator)
    # An aborted Cockpit session must also stop the collector and its browser.
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding='utf-8', errors='replace', start_new_session=True,
    ) as process:
        def cancel(_signum, _frame):
            process_group = process.pid
            try:
                os.killpg(process_group, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process_group, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            raise SystemExit(1)

        previous = signal.signal(signal.SIGTERM, cancel)
        try:
            last_line = ''
            for line in process.stdout:
                if line.strip():
                    last_line = line.rstrip('\r\n')
            return process.wait(), last_line
        finally:
            signal.signal(signal.SIGTERM, previous)


def report_result(report_path, output_directory, status):
    if status not in (0, 1) or not report_path:
        raise ValueError('보고서 생성에 실패했습니다. 입력과 보고서 도구의 설치 상태를 확인해 주세요.')
    report = Path(report_path)
    if not report.is_absolute() or report.suffix.lower() != '.pptx':
        raise ValueError('보고서 도구가 PPTX 생성 경로를 반환하지 않았습니다.')
    report = report.resolve()
    if not report.is_relative_to(output_directory) or not report.is_file():
        raise ValueError('지정한 저장 경로에서 생성된 PPTX를 찾을 수 없습니다.')
    try:
        with ZipFile(report) as presentation:
            presentation.getinfo('ppt/presentation.xml')
    except (BadZipFile, KeyError):
        raise ValueError('생성된 파일이 올바른 PPTX가 아닙니다.') from None

    return {'path': str(report), 'filename': report.name, 'size': report.stat().st_size, 'partial': status == 1}


def generate_report(request, executable=CAPTURE_REPORT):
    if not executable.is_file():
        raise ValueError('호스트에 /usr/share/ablestack/CaptureReport.sh가 설치되어 있는지 확인해 주세요.')
    directory = request.get('output_directory')
    config = request.get('config')
    config_path = request.get('config_path')
    operator = request.get('operator')
    if not isinstance(directory, str) or not Path(directory).is_absolute() or any(ord(c) < 32 for c in directory):
        raise ValueError('보고서 저장 경로를 절대 경로로 입력해 주세요.')
    if config_path is not None:
        if (config is not None or not isinstance(config_path, str) or not Path(config_path).is_absolute() or
                any(ord(c) < 32 for c in config_path)):
            raise ValueError('호스트 site.json의 절대 경로를 입력해 주세요.')
        config_path = Path(config_path)
        if not config_path.is_file():
            raise ValueError('호스트에서 지정한 site.json 파일을 찾을 수 없습니다.')
        try:
            config = json.loads(config_path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError('호스트 site.json 파일을 읽을 수 없습니다. 파일 형식과 권한을 확인해 주세요.') from None
    if not isinstance(config, dict):
        raise ValueError('보고서 설정을 확인해 주세요.')
    deployment = str(config.get('deployment_type', '')).lower()
    hosts = config.get('hosts')
    if deployment == 'standalone':
        if not isinstance(hosts, list) or len(hosts) != 1:
            raise ValueError('Standalone은 Cube 호스트 1대로 구성해야 합니다.')
    elif deployment in ('hci', 'vm'):
        minimum = 3 if deployment == 'hci' else 1
        if not isinstance(hosts, list) or len(hosts) < minimum:
            raise ValueError(f'{deployment.upper()}는 Cube 호스트가 최소 {minimum}대 필요합니다.')
    if operator is not None and (not isinstance(operator, str) or not operator.strip() or
                                 len(operator) > 50 or any(ord(c) < 32 for c in operator)):
        raise ValueError('작업자 값을 확인해 주세요.')

    output_directory = Path(directory).resolve()
    try:
        output_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        raise ValueError('지정한 경로에 보고서를 저장할 수 없습니다.') from None

    if config_path is not None:
        # The collector resolves relative evidence paths from the original site's directory.
        status, report_path = run_report(config_path, output_directory, executable, operator)
    else:
        with tempfile.TemporaryDirectory(prefix='ablestack-capture-report-') as private_dir:
            config_file = Path(private_dir) / 'config.json'
            config_file.touch(mode=0o600)
            config_file.write_text(json.dumps(config, ensure_ascii=False), encoding='utf-8')
            status, report_path = run_report(config_file, output_directory, executable, operator)
    return report_result(report_path, output_directory, status)


def main():
    try:
        request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError('보고서 요청을 확인해 주세요.')
        response = {'report': generate_report(request)}
    except json.JSONDecodeError:
        response = {'error': '보고서 요청을 읽을 수 없습니다.'}
    except ValueError as error:
        response = {'error': str(error)}
    except OSError:
        response = {'error': '보고서 생성 도구를 실행할 수 없습니다.'}
    print(json.dumps(response, ensure_ascii=False))


if __name__ == '__main__':
    main()
