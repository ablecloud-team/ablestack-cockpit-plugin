"""Prepare the input files used to build a center VM initialization image."""

import os
from pathlib import Path


def write_cloudinit_inputs(args):
    inputs = (
        (args.file1, args.text1, 0o644),
        (args.file2, args.text2, 0o600),
        (args.file3, args.text3, 0o644),
    )
    for filename, content, mode in inputs:
        path = Path(filename)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(content)
            if not content.endswith('\n'):
                stream.write('\n')
