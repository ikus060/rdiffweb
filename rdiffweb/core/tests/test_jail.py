# Copyright (C) 2026 IKUS Software. All rights reserved.
# IKUS Software inc. PROPRIETARY/CONFIDENTIAL.
# Use is subject to license terms.

import os
import shutil
import subprocess
import tempfile
import unittest

from tzlocal import get_localzone_name

from rdiffweb.core.jail import run_jailed

USERROOT = tempfile.gettempdir() + '/backups/joe'


class JailTest(unittest.TestCase):
    def setUp(self):
        unittest.TestCase.setUp(self)
        os.makedirs(USERROOT, exist_ok=True)

    def tearDown(self):
        unittest.TestCase.tearDown(self)
        shutil.rmtree(USERROOT, ignore_errors=True)

    def _jail_sh(self, script, **kwargs):
        run_jailed(
            ['bash', '-c', script],
            readwrite_path=USERROOT,
            cwd=USERROOT,
            **kwargs,
        )

    def test_jail(self):
        # Write a file in jail folder
        with open(os.path.join(USERROOT, 'test.txt'), 'w') as f:
            f.write('coucou\n')
            f.write('foo\n')
            f.write('bar\n')
        # Run jail and print content of the file.
        run_jailed(['cat', 'test.txt'], readwrite_path=USERROOT, cwd=USERROOT)

    def test_jail_readonly_bin(self):
        # Skip this test if running as root. Because root can write everywhere
        if os.getuid() == 0:
            return
        # Try to write in /bin directory should fail.
        with self.assertRaises(subprocess.CalledProcessError) as e:
            run_jailed(['touch', '/bin/test.yxy'], readwrite_path=USERROOT)
        self.assertEqual(e.exception.returncode, 1)

    def test_jail_does_not_expose_proc(self):
        with self.assertRaises(subprocess.CalledProcessError):
            run_jailed(['/bin/bash', '-c', 'test -e /proc/1/cmdline'], readwrite_path=USERROOT)

    def test_jail_non_zero_return_code(self):
        # Given a Jail that return a non-zero return code
        with self.assertRaises(subprocess.CalledProcessError) as e:
            run_jailed(['/bin/bash', '-c', 'echo FOO 1>&2; echo Éric 1>&2; exit 22'], readwrite_path=USERROOT)
        # Then an exception is raised
        self.assertIsInstance(e.exception, subprocess.CalledProcessError)
        # The exit code is matching
        self.assertEqual(e.exception.returncode, 22)

    def test_jail_tz(self):
        tz = get_localzone_name()
        run_jailed(['/bin/bash', '-c', 'echo $TZ > tz.txt'], readwrite_path=USERROOT, cwd=USERROOT, env={'TZ': tz})
        with open(os.path.join(USERROOT, 'tz.txt'), 'r') as f:
            self.assertEqual(tz + '\n', f.read(), "timezone should be define in jail")

    def test_jail_locale_and_tz(self):
        self._jail_sh('test "$LANG" = "C.UTF-8" && test -n "$TZ"')

    def test_jail_pid_namespace_shared(self):
        # Namespace id seen from inside the jail, written to the rw folder.
        self._jail_sh('echo $$ > pidns.txt')
        with open(os.path.join(USERROOT, 'pidns.txt')) as f:
            child_pid = f.read().strip()
        self.assertNotEqual(1, child_pid)

    def test_jail_no_routes(self):
        # No default route, so nothing can leave the namespace.
        self._jail_sh('test -z "$(ip route)"')

    def test_jail_no_external_address(self):
        # Only 127.0.0.1 / ::1 on lo.
        self._jail_sh('! ip -o addr | grep -v " lo " | grep -q .')

    def test_jail_minimal_dev(self):
        self._jail_sh('test -e /dev/null && ! test -e /dev/sda && ! test -e /dev/mem && ! test -e /dev/kmsg')

    def test_jail_cannot_read_kernel_files(self):
        self._jail_sh('! cat /proc/kcore >/dev/null 2>&1 && ! dmesg >/dev/null 2>&1')

    def test_jail_propagates_exit_code(self):
        with self.assertRaises(subprocess.CalledProcessError) as ctx:
            self._jail_sh('exit 42')
        self.assertEqual(ctx.exception.returncode, 42)

    def test_jail_env_is_clean(self):
        os.environ['SECRET_TOKEN'] = 'hunter2'
        try:
            self._jail_sh('test -z "${SECRET_TOKEN:-}"')
        finally:
            del os.environ['SECRET_TOKEN']
