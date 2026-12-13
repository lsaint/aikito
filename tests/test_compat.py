import ctypes
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from aikito.compat import (
    atomic_write_bytes,
    atomic_write_private,
    can_symlink,
    check_credential_permissions,
    check_directory_permissions_batch,
    ensure_private_directory_chain,
    get_default_editor,
    get_permission_fix_cmd,
    get_workspace_config_dir,
    init_console_encoding,
    is_reparse_point,
    is_windows,
    launch_browser,
    resolve_executable,
    safe_relative_path,
    safe_symlink,
    secure_file_permissions,
    split_command,
)


class AikitoPlatformTest(unittest.TestCase):
    def test_is_windows(self) -> None:
        expected = sys.platform == "win32"
        self.assertEqual(is_windows(), expected)

    def test_init_console_encoding(self) -> None:
        init_console_encoding()

    def test_can_symlink(self) -> None:
        can_symlink.cache_clear()
        result = can_symlink()
        self.assertIsInstance(result, bool)

    def test_can_symlink_force_copy_env(self) -> None:
        can_symlink.cache_clear()
        with patch.dict(os.environ, {"AIKITO_FORCE_NO_SYMLINK": "1"}):
            self.assertFalse(can_symlink())
        can_symlink.cache_clear()

    def test_require_symlink_support(self) -> None:
        from aikito.compat import require_symlink_support

        with patch("aikito.compat.can_symlink", return_value=True):
            require_symlink_support()

        with patch("aikito.compat.can_symlink", return_value=False):
            with patch("sys.stderr"):
                with self.assertRaises(SystemExit) as cm:
                    require_symlink_support()
                self.assertEqual(cm.exception.code, 1)

    def test_secure_file_permissions(self) -> None:

        with tempfile.TemporaryDirectory() as tmpdir:
            f = Path(tmpdir) / "secret.toml"
            f.write_text("secret = 123", encoding="utf-8")
            with patch("aikito.compat.is_windows", return_value=False):
                self.assertTrue(secure_file_permissions(f))

            with patch("aikito.compat.is_windows", return_value=True):
                mock_proc = MagicMock(returncode=0)
                with patch("subprocess.run", return_value=mock_proc) as mock_run:
                    self.assertTrue(secure_file_permissions(f))
                    self.assertIn("icacls", mock_run.call_args.args[0][0])
                    self.assertIn("/inheritance:r", mock_run.call_args.args[0])

    def test_safe_symlink_posix(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source.txt"
            source.write_text("hello")
            target = tmp / "target.txt"

            success = safe_symlink(source, target)
            self.assertTrue(success)
            self.assertTrue(target.is_symlink())
            self.assertEqual(target.read_text(), "hello")

    def test_safe_symlink_windows_privilege_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source = tmp / "source.txt"
            source.write_text("hello")
            target = tmp / "target.txt"

            win_err = OSError("A required privilege is not held by the client")
            win_err.winerror = 1314

            with patch("aikito.compat.is_windows", return_value=True):
                with patch.object(Path, "symlink_to", side_effect=win_err):
                    with patch("sys.stderr"):
                        success = safe_symlink(source, target)
                        self.assertFalse(success)

    def test_safe_symlink_windows_directory_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            source_dir = tmp / "source_dir"
            source_dir.mkdir()
            target_dir = tmp / "target_dir"

            with patch("aikito.compat.is_windows", return_value=True):
                with patch.object(Path, "symlink_to") as mock_symlink:
                    safe_symlink(source_dir, target_dir)
                    mock_symlink.assert_called_once_with(
                        source_dir, target_is_directory=True
                    )

    def test_check_credential_permissions_posix(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            f = tmp / "cred.json"
            f.write_text("{}")

            mock_stat_600 = MagicMock()
            mock_stat_600.st_mode = 0o100600
            mock_stat_644 = MagicMock()
            mock_stat_644.st_mode = 0o100644

            with patch("aikito.compat.is_windows", return_value=False):
                with patch.object(Path, "stat", return_value=mock_stat_600):
                    is_secure, desc = check_credential_permissions(f)
                    self.assertTrue(is_secure)
                    self.assertEqual(desc, "0o600")

                with patch.object(Path, "stat", return_value=mock_stat_644):
                    is_secure, desc = check_credential_permissions(f)
                    self.assertFalse(is_secure)

    def test_check_credential_permissions_windows_sid_based(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            f = tmp / "cred.json"
            f.write_text("{}")

            with patch("aikito.compat.is_windows", return_value=True):
                owner_sid = "S-1-5-21-1234-5678-9012-1001"

                def make_run(whoami_out: str, ps_out: str, ps_rc: int = 0):
                    whoami_res = MagicMock(returncode=0, stdout=whoami_out)
                    ps_res = MagicMock(returncode=ps_rc, stdout=ps_out)
                    return [whoami_res, ps_res]

                # Secure: only owner, SYSTEM, Administrators
                safe_ps_out = f"{owner_sid}\nS-1-5-18\nS-1-5-32-544\n"
                with patch(
                    "subprocess.run",
                    side_effect=make_run(
                        f'"DOMAIN\\\\user","{owner_sid}"', safe_ps_out
                    ),
                ):
                    is_secure, desc = check_credential_permissions(f)
                    self.assertTrue(is_secure)

                # Insecure: EVERYONE SID (S-1-1-0) granted — locale-independent
                insecure_ps_out = f"{owner_sid}\nS-1-5-18\nS-1-1-0\n"
                with patch(
                    "subprocess.run",
                    side_effect=make_run(
                        f'"DOMAIN\\\\user","{owner_sid}"', insecure_ps_out
                    ),
                ):
                    is_secure, desc = check_credential_permissions(f)
                    self.assertFalse(is_secure)
                    self.assertIn("S-1-1-0", desc)

                # PowerShell failure → unchecked
                with patch(
                    "subprocess.run",
                    side_effect=make_run(
                        f'"DOMAIN\\\\user","{owner_sid}"', "", ps_rc=1
                    ),
                ):
                    is_secure, desc = check_credential_permissions(f)
                    self.assertFalse(is_secure)
                    self.assertIn("ACL unchecked", desc)

    def test_windows_directory_acl_batch_checks_each_path_and_fails_closed(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            paths = [root / "o'brien", root / "other"]
            for path in paths:
                path.mkdir()
            owner = "S-1-5-21-1001"
            responses = [
                MagicMock(returncode=0, stdout=f'"DOMAIN\\user","{owner}"'),
                MagicMock(
                    returncode=0,
                    stdout="\n".join(
                        [json.dumps([owner, "S-1-5-18"]), json.dumps(["S-1-1-0"])]
                    ),
                ),
            ]
            with (
                patch("aikito.compat.is_windows", return_value=True),
                patch("subprocess.run", side_effect=responses) as run,
            ):
                checks = check_directory_permissions_batch(paths)
            self.assertTrue(checks[0][0])
            self.assertFalse(checks[1][0])
            self.assertIn("S-1-1-0", checks[1][1])
            self.assertEqual(run.call_count, 2)
            self.assertIn("o''brien", run.call_args.args[0][-1])

            for output in ("[]", "invalid", "[]\n[1]"):
                with (
                    patch("aikito.compat.is_windows", return_value=True),
                    patch(
                        "subprocess.run",
                        side_effect=[
                            MagicMock(returncode=0, stdout=f'"user","{owner}"'),
                            MagicMock(returncode=0, stdout=output),
                        ],
                    ),
                ):
                    self.assertTrue(
                        all(
                            not secure
                            for secure, _ in check_directory_permissions_batch(paths)
                        )
                    )

    def test_get_permission_fix_cmd(self) -> None:
        # POSIX: quoted path for spaces
        p = Path("/home/user/my files/.claude.json")
        with patch("aikito.compat.is_windows", return_value=False):
            cmd = get_permission_fix_cmd(p)
            self.assertIn("chmod 600", cmd)
            self.assertIn('"', cmd)  # path must be quoted

        # Windows: absolute path, no bare ~
        win_path = Path("C:/Users/user/.claude.json")
        with patch("aikito.compat.is_windows", return_value=True):
            cmd = get_permission_fix_cmd(win_path)
            self.assertIn("icacls", cmd)
            self.assertNotIn("icacls ~", cmd)  # ~ must not appear as first path char

    def test_check_credential_permissions_windows_ps_path_single_quote(self) -> None:
        """Paths containing single quotes must not break the PowerShell script."""
        with tempfile.TemporaryDirectory() as tmpdir:
            f = Path(tmpdir) / "cred.json"
            f.write_text("{}")
            with patch("aikito.compat.is_windows", return_value=True):
                owner_sid = "S-1-5-21-9999"
                whoami_out = f'"DOMAIN\\\\user","{owner_sid}"'
                ps_out = f"{owner_sid}\nS-1-5-18\n"

                captured: list[list] = []

                def fake_run(args, **kw):
                    captured.append(list(args))
                    if "whoami" in args[0]:
                        return MagicMock(returncode=0, stdout=whoami_out)
                    return MagicMock(returncode=0, stdout=ps_out)

                with patch("subprocess.run", side_effect=fake_run):
                    # Patch path to include a single quote
                    tricky = Path("/home/user/o'brien/.claude.json")
                    with patch.object(Path, "exists", return_value=True):
                        with patch("aikito.compat.is_windows", return_value=True):
                            check_credential_permissions(tricky)
                # The PowerShell command arg must escape single quotes with ''
                ps_call = next(c for c in captured if "powershell" in c[0])
                ps_cmd = ps_call[-1]
                self.assertNotIn(
                    "o'brien", ps_cmd
                )  # raw unescaped quote must not appear
                self.assertIn("o''brien", ps_cmd)  # doubled quote must appear

    def test_resolve_executable(self) -> None:
        cmd = ["claude", "mcp", "list"]
        with patch("aikito.compat.is_windows", return_value=True):
            with patch(
                "shutil.which",
                return_value=r"C:\Users\test\AppData\Roaming\npm\claude.cmd",
            ):
                resolved = resolve_executable(cmd)
                self.assertEqual(
                    resolved[0], r"C:\Users\test\AppData\Roaming\npm\claude.cmd"
                )
                self.assertEqual(resolved[1:], ["mcp", "list"])

        with patch("aikito.compat.is_windows", return_value=False):
            resolved = resolve_executable(cmd)
            self.assertEqual(resolved, cmd)

    def test_split_command(self) -> None:
        self.assertEqual(split_command(""), [])
        posix_cmd = 'code --wait --file "my file.txt"'
        self.assertEqual(
            split_command(posix_cmd), ["code", "--wait", "--file", "my file.txt"]
        )

        with patch("aikito.compat.is_windows", return_value=True):
            win_cmd = r'C:\Users\test\code.cmd --wait "C:\My Files\doc.txt"'
            res = split_command(win_cmd)
            self.assertEqual(
                res, [r"C:\Users\test\code.cmd", "--wait", r"C:\My Files\doc.txt"]
            )

    def test_launch_browser(self) -> None:
        with patch("aikito.compat.is_windows", return_value=True):
            with patch("os.startfile", create=True) as mock_startfile:
                launch_browser("http://127.0.0.1:8765")
                mock_startfile.assert_called_once_with("http://127.0.0.1:8765")

        with patch("aikito.compat.is_windows", return_value=False):
            with patch("webbrowser.open") as mock_open:
                launch_browser("http://127.0.0.1:8765")
                mock_open.assert_called_once_with("http://127.0.0.1:8765")

    def test_get_workspace_config_dir(self) -> None:
        home = Path("/Users/test")
        with patch("aikito.compat.is_windows", return_value=False):
            with patch.dict(
                os.environ, {"XDG_CONFIG_HOME": "/custom/config"}, clear=True
            ):
                self.assertEqual(
                    get_workspace_config_dir(home), Path("/custom/config/aikito")
                )

        with patch("aikito.compat.is_windows", return_value=True):
            appdata = "/Users/test/AppData/Roaming"
            with patch.dict(os.environ, {"APPDATA": appdata}, clear=True):
                self.assertEqual(
                    get_workspace_config_dir(home),
                    Path(appdata) / "aikito",
                )

    def test_get_default_editor(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with patch("aikito.compat.is_windows", return_value=False):
                self.assertEqual(get_default_editor(), "vi")

            with patch("aikito.compat.is_windows", return_value=True):
                self.assertEqual(get_default_editor(), "notepad")

        with patch.dict(os.environ, {"EDITOR": "code --wait"}, clear=True):
            self.assertEqual(get_default_editor(), "code --wait")

    def test_safe_relative_path(self) -> None:
        home = Path("/home/user")
        sub = Path("/home/user/projects/demo")
        self.assertEqual(safe_relative_path(sub, home), "~/projects/demo")

        other_drive = Path("/other/path")
        self.assertEqual(safe_relative_path(other_drive, home), other_drive.as_posix())

    def test_is_directory_case_sensitive_windows_read_only(self) -> None:
        from aikito.compat import is_directory_case_sensitive

        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            # When on Windows and NtQueryInformationFile reports case-sensitive flag
            with patch("aikito.compat.is_windows", return_value=True):
                mock_kernel32 = MagicMock()
                mock_kernel32.CreateFileW.return_value = 123
                mock_ntdll = MagicMock()

                def mock_nt_query(handle, io_status, info_ptr, size, info_cls):
                    # Set Flags = 1 (case-sensitive)
                    info_ptr._obj.Flags = 1
                    return 0

                mock_ntdll.NtQueryInformationFile.side_effect = mock_nt_query
                with patch.dict(
                    "sys.modules",
                    {
                        "ctypes": MagicMock(
                            windll=MagicMock(kernel32=mock_kernel32, ntdll=mock_ntdll),
                            Structure=MagicMock(),
                            byref=lambda x: MagicMock(_obj=x),
                            sizeof=lambda x: 4,
                            c_ulong=MagicMock,
                            c_void_p=MagicMock,
                            c_uint32=MagicMock,
                        )
                    },
                ):
                    # Pure read-only, verifies without writing files
                    is_directory_case_sensitive(p)
                    # Verify no temporary files were created in td
                    self.assertEqual(len(list(p.iterdir())), 0)

    def test_normalize_identity_path_preserves_case_sensitive_windows_dir(self) -> None:
        from aikito.skill_state import _normalize_identity_path

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "CheckoutA"
            p.mkdir()
            with patch("aikito.skill_state.is_windows", return_value=True):
                # If case-sensitive directory, do NOT lowercase
                with patch(
                    "aikito.compat.is_directory_case_sensitive", return_value=True
                ):
                    norm = _normalize_identity_path(p)
                    self.assertIn("CheckoutA", norm)

                # If case-insensitive directory, lowercase
                with patch(
                    "aikito.compat.is_directory_case_sensitive", return_value=False
                ):
                    norm = _normalize_identity_path(p)
                    self.assertNotIn("CheckoutA", norm)
                    self.assertIn("checkouta", norm)

    def test_is_reparse_point(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            regular_file = root / "regular.txt"
            regular_file.write_text("content", encoding="utf-8")
            non_existent = root / "does_not_exist.txt"

            # POSIX checks
            with patch("aikito.compat.is_windows", return_value=False):
                self.assertFalse(is_reparse_point(regular_file))
                self.assertFalse(is_reparse_point(non_existent))
                symlink = root / "link.txt"
                symlink.symlink_to(regular_file)
                self.assertTrue(is_reparse_point(symlink))

            # Windows checks
            with patch("aikito.compat.is_windows", return_value=True):
                # Non-existent file must never be a reparse point
                self.assertFalse(is_reparse_point(non_existent))

                mock_kernel32 = MagicMock()
                mock_windll = MagicMock(kernel32=mock_kernel32)
                with patch.object(ctypes, "windll", mock_windll, create=True):
                    # Regular file returning 0x80 (NORMAL)
                    mock_kernel32.GetFileAttributesW.return_value = 0x80
                    self.assertFalse(is_reparse_point(regular_file))

                    # Reparse point returning 0x400
                    mock_kernel32.GetFileAttributesW.return_value = 0x400
                    self.assertTrue(is_reparse_point(regular_file))

                    # Signed -1 error return (INVALID_FILE_ATTRIBUTES) fallback to is_symlink
                    mock_kernel32.GetFileAttributesW.return_value = -1
                    self.assertFalse(is_reparse_point(regular_file))
                    self.assertTrue(is_reparse_point(symlink))

    def test_atomic_write_bytes_and_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            normal = root / "sub" / "normal.txt"
            atomic_write_bytes(normal, b"hello\n")
            self.assertEqual(normal.read_bytes(), b"hello\n")

            private = root / "secret.bin"
            atomic_write_private(private, "secret-token\n", sync_dir=True)
            self.assertEqual(private.read_text(encoding="utf-8"), "secret-token\n")
            if sys.platform != "win32":
                self.assertEqual(stat.S_IMODE(private.stat().st_mode), 0o600)

            # Exclusive link commit rejects overwriting existing file without leaving temp files
            with self.assertRaises(FileExistsError):
                atomic_write_private(private, "other", commit=os.link, sync_dir=False)
            self.assertEqual(private.read_text(encoding="utf-8"), "secret-token\n")
            self.assertEqual(
                [p.name for p in root.iterdir() if p.name.startswith(".")], []
            )

            # Security failure hook prevents publish and cleans up temp file
            failing = root / "fail.bin"
            with self.assertRaises(PermissionError):
                atomic_write_private(
                    failing,
                    b"nope",
                    secure_file_fn=lambda _p: False,
                )
            self.assertFalse(failing.exists())
            self.assertEqual(
                [p.name for p in root.iterdir() if p.name.startswith(".")], []
            )

    def test_ensure_private_directory_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            nested = root / "a" / "b"
            self.assertFalse(ensure_private_directory_chain(nested, create=False))
            self.assertTrue(ensure_private_directory_chain(nested, create=True))
            self.assertTrue(nested.is_dir())

            # Symlink segment must fail closed
            real_dir = root / "real"
            real_dir.mkdir()
            link_dir = root / "linked"
            link_dir.symlink_to(real_dir)
            with self.assertRaises(PermissionError):
                ensure_private_directory_chain(link_dir / "child", create=True)


if __name__ == "__main__":
    unittest.main()
