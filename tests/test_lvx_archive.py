from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

import pytest

from luvatrix_core.core.capability_policy import compute_app_content_hash
from luvatrix_core.install.lvx_archive import (
    LVX_APP_PREFIX,
    LVX_DEFAULT_SIGNED_AT,
    LVX_FIXED_ZIP_TIMESTAMP,
    LVX_FORMAT_VERSION,
    LVX_MANIFEST_ENTRY,
    LVX_SIGNATURE_ENTRY,
    CallbackLvxSigner,
    CallbackLvxVerifier,
    HmacSha256LvxSigner,
    HmacSha256LvxVerifier,
    KeyringLvxVerifier,
    LvxArchiveError,
    LvxInspectionResult,
    LvxManifest,
    LvxPackResult,
    LvxSecurityError,
    LvxSignature,
    LvxSignatureError,
    LvxSigner,
    LvxTamperError,
    LvxUnpackResult,
    LvxVerificationResult,
    LvxVerifier,
    build_signing_payload,
    inspect_lvx,
    pack_lvx,
    unpack_lvx,
    verify_lvx,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
HELLO_WORLD_DIR = REPO_ROOT / "examples" / "hello_world"


def _write_sample_app(
    app_dir: Path,
    *,
    app_id: str = "dev.luvatrix.shareable",
    version: str = "1.4.2",
    platform_support: list[str] | None = None,
    required_capabilities: list[str] | None = None,
    optional_capabilities: list[str] | None = None,
    extra_files: dict[str, str | bytes] | None = None,
) -> Path:
    app_dir.mkdir(parents=True, exist_ok=True)
    req_caps = ["window.write", "storage.app"] if required_capabilities is None else required_capabilities
    opt_caps = ["desktop.notifications"] if optional_capabilities is None else optional_capabilities

    lines = [
        f'app_id = "{app_id}"',
        'protocol_version = "3"',
        f'version = "{version}"',
        'entrypoint = "app_main:create"',
        f"required_capabilities = {json.dumps(req_caps)}",
        f"optional_capabilities = {json.dumps(opt_caps)}",
    ]
    if platform_support is not None:
        lines.append(f"platform_support = {json.dumps(platform_support)}")
    (app_dir / "app.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    files = extra_files if extra_files is not None else {
        "app_main.py": "def create():\n    return 'hello-lvx'\n",
        "assets/greeting.txt": "portable luvatrix archive\n",
    }
    for rel, content in files.items():
        target = app_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
    return app_dir


def _rewrite_zip(
    src_zip: Path,
    dst_zip: Path,
    *,
    replacements: dict[str, bytes] | None = None,
    removals: set[str] | None = None,
    additions: list[tuple[str | zipfile.ZipInfo, bytes]] | None = None,
) -> Path:
    replacements = replacements or {}
    removals = removals or set()
    additions = additions or []
    with zipfile.ZipFile(src_zip, "r") as zin, zipfile.ZipFile(dst_zip, "w") as zout:
        for info in zin.infolist():
            if info.filename in removals:
                continue
            data = replacements.get(info.filename, zin.read(info.filename))
            new_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.create_system = info.create_system
            new_info.external_attr = info.external_attr
            zout.writestr(new_info, data)
        for entry, data in additions:
            if isinstance(entry, zipfile.ZipInfo):
                zout.writestr(entry, data)
            else:
                zinfo = zipfile.ZipInfo(filename=entry, date_time=LVX_FIXED_ZIP_TIMESTAMP)
                zinfo.compress_type = zipfile.ZIP_DEFLATED
                zout.writestr(zinfo, data)
    return dst_zip


# ---------------------------------------------------------------------------
# 1. Lazy stdlib-only / torch-free import isolation
# ---------------------------------------------------------------------------


def test_lvx_archive_imports_without_torch_or_platform_modules() -> None:
    code = (
        "import sys; "
        "import luvatrix_core.install.lvx_archive as lvx; "
        "assert 'torch' not in sys.modules, 'torch imported eagerly'; "
        "plat = [m for m in sys.modules if m.startswith('luvatrix_core.platform')]; "
        "assert not plat, f'platform modules imported eagerly: {plat}'; "
        "assert lvx.LVX_FORMAT_VERSION == 1"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


# ---------------------------------------------------------------------------
# 2. Deterministic pack reproducibility & VCS/cache/venv exclusion
# ---------------------------------------------------------------------------


def test_pack_lvx_is_byte_for_byte_deterministic_and_excludes_junk(tmp_path: Path) -> None:
    src_a = _write_sample_app(tmp_path / "ws_a", platform_support=["macos", "linux"])
    src_b = _write_sample_app(tmp_path / "ws_b", platform_support=["macos", "linux"])

    # Add VCS, cache, venv, and runtime metadata junk ONLY to ws_a.
    for junk_rel in (
        ".git/HEAD",
        ".git/objects/pack/dummy",
        "__pycache__/app_main.cpython-314.pyc",
        "assets/__pycache__/ignored.pyc",
        ".venv/bin/python",
        "venv/pyvenv.cfg",
        ".luvatrix/mcp-session.json",
        ".pytest_cache/README.md",
        ".mypy_cache/3.14/data.json",
        ".ruff_cache/CACHEDIR.TAG",
        ".DS_Store",
    ):
        junk_path = src_a / junk_rel
        junk_path.parent.mkdir(parents=True, exist_ok=True)
        junk_path.write_text("transient-junk\n", encoding="utf-8")

    signer = HmacSha256LvxSigner(key_id="release-2026", secret=b"super-secret-signing-key")
    out_a = tmp_path / "dist" / "app_a.lvx"
    out_b = tmp_path / "dist" / "app_b.lvx"

    res_a = pack_lvx(src_a, out_a, signer=signer)
    res_b = pack_lvx(src_b, out_b, signer=signer)

    assert isinstance(res_a, LvxPackResult)
    assert out_a.read_bytes() == out_b.read_bytes()
    assert res_a.manifest == res_b.manifest
    assert res_a.signature == res_b.signature
    assert res_a.manifest_sha256 == res_b.manifest_sha256

    with zipfile.ZipFile(out_a, "r") as zf:
        infos = zf.infolist()
        names = [info.filename for info in infos]
        assert names[0] == LVX_MANIFEST_ENTRY
        assert names[1] == LVX_SIGNATURE_ENTRY
        payload_names = names[2:]
        assert payload_names == sorted(payload_names)
        assert all(name.startswith(LVX_APP_PREFIX) for name in payload_names)
        assert payload_names == [
            "app/app.toml",
            "app/app_main.py",
            "app/assets/greeting.txt",
        ]
        for info in infos:
            assert info.date_time == LVX_FIXED_ZIP_TIMESTAMP

        # Verify canonical sorted JSON serialization.
        raw_manifest = zf.read(LVX_MANIFEST_ENTRY).decode("utf-8")
        parsed_manifest = json.loads(raw_manifest)
        assert raw_manifest == json.dumps(
            parsed_manifest,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        assert parsed_manifest["format_version"] == LVX_FORMAT_VERSION
        assert parsed_manifest["app_id"] == "dev.luvatrix.shareable"
        assert parsed_manifest["version"] == "1.4.2"
        assert parsed_manifest["platform_support"] == ["macos", "linux"]
        assert parsed_manifest["capabilities"] == {
            "required": ["window.write", "storage.app"],
            "optional": ["desktop.notifications"],
        }
        assert parsed_manifest["content_sha256"] == compute_app_content_hash(src_b)

        raw_sig = zf.read(LVX_SIGNATURE_ENTRY).decode("utf-8")
        parsed_sig = json.loads(raw_sig)
        assert parsed_sig["algorithm"] == "hmac-sha256"
        assert parsed_sig["key_id"] == "release-2026"
        assert parsed_sig["manifest_sha256"] == hashlib.sha256(raw_manifest.encode("utf-8")).hexdigest()
        assert parsed_sig["signed_at"] == LVX_DEFAULT_SIGNED_AT
        assert len(base64.b64decode(parsed_sig["signature"], validate=True)) == 32


# ---------------------------------------------------------------------------
# 3. Full pack -> inspect -> verify -> unpack round-trip
# ---------------------------------------------------------------------------


def test_round_trip_hello_world_pack_inspect_verify_unpack(tmp_path: Path) -> None:
    signer = HmacSha256LvxSigner(key_id="ci-key-1", secret=b"hello-world-hmac-key")
    verifier = HmacSha256LvxVerifier({"ci-key-1": b"hello-world-hmac-key"})
    archive_path = tmp_path / "hello_world.lvx"

    pack_res = pack_lvx(HELLO_WORLD_DIR, archive_path, signer=signer)
    expected_content_hash = compute_app_content_hash(HELLO_WORLD_DIR)
    assert pack_res.manifest.content_sha256 == expected_content_hash
    assert pack_res.manifest.app_id == "examples.hello_world"
    assert pack_res.manifest.format_version == 1

    inspected = inspect_lvx(archive_path)
    assert isinstance(inspected, LvxInspectionResult)
    assert inspected.is_signed is True
    assert inspected.manifest == pack_res.manifest
    assert inspected.signature == pack_res.signature
    assert inspected.manifest_sha256 == pack_res.manifest_sha256
    assert "window.write" in inspected.manifest.required_capabilities
    assert "app.toml" in inspected.manifest.files
    assert "app_main.py" in inspected.manifest.files

    verified = verify_lvx(archive_path, verifier=verifier)
    assert isinstance(verified, LvxVerificationResult)
    assert verified.signature_verified is True
    assert verified.manifest.content_sha256 == expected_content_hash
    assert verified.file_count == len(pack_res.manifest.files)

    dest_dir = tmp_path / "unpacked_hello"
    unpacked = unpack_lvx(archive_path, dest_dir, verifier=verifier)
    assert isinstance(unpacked, LvxUnpackResult)
    assert unpacked.dest_dir == dest_dir
    assert unpacked.verification.signature_verified is True
    assert compute_app_content_hash(dest_dir) == expected_content_hash
    assert (dest_dir / "app.toml").read_bytes() == (HELLO_WORLD_DIR / "app.toml").read_bytes()
    assert (dest_dir / "app_main.py").read_bytes() == (HELLO_WORLD_DIR / "app_main.py").read_bytes()


def test_round_trip_preserves_safe_permissions_and_executable_bit(tmp_path: Path) -> None:
    src = _write_sample_app(
        tmp_path / "exec_app",
        extra_files={
            "app_main.py": "def create():\n    return None\n",
            "bin/helper.sh": "#!/bin/sh\necho ok\n",
        },
    )
    script_path = src / "bin" / "helper.sh"
    if os.name == "posix":
        os.chmod(script_path, 0o755)
        os.chmod(src / "app_main.py", 0o644)

    signer = HmacSha256LvxSigner("k1", b"perm-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"perm-key")
    archive = tmp_path / "exec_app.lvx"
    pack_lvx(src, archive, signer=signer, signed_at="2026-12-02T05:00:00Z")

    dest = tmp_path / "unpacked_exec"
    unpack_lvx(archive, dest, verifier=verifier)
    assert compute_app_content_hash(dest) == compute_app_content_hash(src)

    if os.name == "posix":
        unpacked_script_mode = stat.S_IMODE(os.lstat(dest / "bin" / "helper.sh").st_mode)
        unpacked_py_mode = stat.S_IMODE(os.lstat(dest / "app_main.py").st_mode)
        assert unpacked_script_mode & stat.S_IXUSR
        assert not (unpacked_script_mode & (stat.S_IWGRP | stat.S_IWOTH | stat.S_ISUID | stat.S_ISGID))
        assert not (unpacked_py_mode & (stat.S_IXUSR | stat.S_IWGRP | stat.S_IWOTH))


# ---------------------------------------------------------------------------
# 4. Unsigned archives: fail-closed by default, explicit opt-in
# ---------------------------------------------------------------------------


def test_unsigned_archives_fail_closed_by_default(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "unsigned_src")
    archive = tmp_path / "unsigned.lvx"

    with pytest.raises(LvxSignatureError, match="signer"):
        pack_lvx(src, archive)
    assert not archive.exists()

    pack_res = pack_lvx(src, archive, allow_unsigned=True)
    assert pack_res.signature is None
    assert archive.is_file()

    inspected = inspect_lvx(archive)
    assert inspected.is_signed is False
    assert inspected.signature is None

    with pytest.raises(LvxSignatureError, match="unsigned"):
        verify_lvx(archive)

    dest = tmp_path / "should_not_exist"
    with pytest.raises(LvxSignatureError, match="unsigned"):
        unpack_lvx(archive, dest)
    assert not dest.exists()

    # Explicit opt-in allows verifying and unpacking unsigned archives while still checking digests.
    verified = verify_lvx(archive, require_signature=False)
    assert verified.signature_verified is False
    assert verified.manifest.content_sha256 == compute_app_content_hash(src)

    unpack_lvx(archive, dest, require_signature=False)
    assert compute_app_content_hash(dest) == compute_app_content_hash(src)


def test_verify_signed_archive_without_verifier_fails_closed(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "signed_src")
    archive = tmp_path / "signed.lvx"
    pack_lvx(src, archive, signer=HmacSha256LvxSigner("k1", b"secret-k1"))

    with pytest.raises(LvxSignatureError, match="verifier"):
        verify_lvx(archive)


# ---------------------------------------------------------------------------
# 5. Pluggable signing / verification protocol (HMAC keyring, Callback, Keyring)
# ---------------------------------------------------------------------------


def test_hmac_keyring_supports_multiple_keys_and_rejects_unknown_or_wrong_key(
    tmp_path: Path,
) -> None:
    src = _write_sample_app(tmp_path / "keyring_src")
    signer_k1 = HmacSha256LvxSigner("key-v1", b"secret-v1-alpha")
    signer_k2 = HmacSha256LvxSigner("key-v2", b"secret-v2-beta")
    signer_unknown = HmacSha256LvxSigner("key-unknown", b"secret-unknown")
    signer_wrong_secret = HmacSha256LvxSigner("key-v1", b"wrong-secret-value")

    assert "secret-v1-alpha" not in repr(signer_k1)

    keyring = HmacSha256LvxVerifier(
        {
            "key-v1": b"secret-v1-alpha",
            "key-v2": b"secret-v2-beta",
        }
    )
    assert "secret-v1-alpha" not in repr(keyring)
    assert "secret-v2-beta" not in repr(keyring)

    arc_1 = tmp_path / "v1.lvx"
    arc_2 = tmp_path / "v2.lvx"
    arc_unknown = tmp_path / "unknown.lvx"
    arc_wrong = tmp_path / "wrong.lvx"

    pack_lvx(src, arc_1, signer=signer_k1)
    pack_lvx(src, arc_2, signer=signer_k2)
    pack_lvx(src, arc_unknown, signer=signer_unknown)
    pack_lvx(src, arc_wrong, signer=signer_wrong_secret)

    assert verify_lvx(arc_1, verifier=keyring).signature_verified is True
    assert verify_lvx(arc_2, verifier=keyring).signature_verified is True

    with pytest.raises(LvxSignatureError):
        verify_lvx(arc_unknown, verifier=keyring)

    with pytest.raises(LvxSignatureError):
        verify_lvx(arc_wrong, verifier=keyring)

    with pytest.raises(ValueError):
        HmacSha256LvxSigner("k", b"")


def test_callback_and_composite_keyring_verifiers_support_pluggable_algorithms(
    tmp_path: Path,
) -> None:
    src = _write_sample_app(tmp_path / "custom_alg_src")
    custom_secret = b"ed25519-simulated-key-material"

    def _custom_sign(payload: bytes) -> bytes:
        return hashlib.sha512(custom_secret + payload).digest()

    def _custom_verify(payload: bytes, signature: bytes, algorithm: str, key_id: str) -> bool:
        if algorithm != "ed25519-sim" or key_id != "ed-key-1":
            return False
        expected = hashlib.sha512(custom_secret + payload).digest()
        return hmac.compare_digest(expected, signature)

    custom_signer = CallbackLvxSigner(
        algorithm="ed25519-sim",
        key_id="ed-key-1",
        sign_fn=_custom_sign,
    )
    hmac_signer = HmacSha256LvxSigner("hmac-key-1", b"hmac-secret-1")

    cb_verifier = CallbackLvxVerifier(
        _custom_verify,
        allowed_algorithms={"ed25519-sim"},
        allowed_key_ids={"ed-key-1"},
    )
    composite = KeyringLvxVerifier(
        {
            "ed-key-1": cb_verifier,
            "hmac-key-1": HmacSha256LvxVerifier.from_key("hmac-key-1", b"hmac-secret-1"),
        }
    )

    arc_custom = tmp_path / "custom.lvx"
    arc_hmac = tmp_path / "hmac.lvx"
    pack_lvx(src, arc_custom, signer=custom_signer)
    pack_lvx(src, arc_hmac, signer=hmac_signer)

    assert verify_lvx(arc_custom, verifier=cb_verifier).signature_verified is True
    assert verify_lvx(arc_custom, verifier=composite).signature_verified is True
    assert verify_lvx(arc_hmac, verifier=composite).signature_verified is True

    # Wrong verifier algorithm fails closed.
    with pytest.raises(LvxSignatureError):
        verify_lvx(arc_hmac, verifier=cb_verifier)

    # Confirm signing payload helper matches what CallbackLvxSigner signed.
    with zipfile.ZipFile(arc_custom, "r") as zf:
        raw_manifest = zf.read(LVX_MANIFEST_ENTRY)
        sig_obj = json.loads(zf.read(LVX_SIGNATURE_ENTRY))
    rebuilt_payload = build_signing_payload(
        manifest_bytes=raw_manifest,
        algorithm=sig_obj["algorithm"],
        key_id=sig_obj["key_id"],
        signed_at=sig_obj["signed_at"],
    )
    raw_sig = base64.b64decode(sig_obj["signature"], validate=True)
    assert _custom_verify(rebuilt_payload, raw_sig, "ed25519-sim", "ed-key-1")


# ---------------------------------------------------------------------------
# 6. Tamper detection (payload byte, manifest, signature, signed_at, missing file)
# ---------------------------------------------------------------------------


def test_verify_and_unpack_reject_tampered_payload_byte(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "tamper_src")
    signer = HmacSha256LvxSigner("k1", b"tamper-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"tamper-key")

    good_arc = tmp_path / "good.lvx"
    bad_arc = tmp_path / "tampered_payload.lvx"
    pack_lvx(src, good_arc, signer=signer)

    with zipfile.ZipFile(good_arc, "r") as zf:
        orig = zf.read("app/app_main.py")
    mutated = bytearray(orig)
    mutated[0] ^= 0x01
    _rewrite_zip(good_arc, bad_arc, replacements={"app/app_main.py": bytes(mutated)})

    with pytest.raises(LvxTamperError):
        verify_lvx(bad_arc, verifier=verifier)

    dest = tmp_path / "must_stay_absent"
    with pytest.raises(LvxTamperError):
        unpack_lvx(bad_arc, dest, verifier=verifier)
    assert not dest.exists()


def test_verify_rejects_tampered_manifest_and_tampered_signature_fields(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "manifest_tamper_src")
    signer = HmacSha256LvxSigner("k1", b"manifest-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"manifest-key")

    good_arc = tmp_path / "good.lvx"
    pack_lvx(src, good_arc, signer=signer)

    with zipfile.ZipFile(good_arc, "r") as zf:
        manifest_obj = json.loads(zf.read(LVX_MANIFEST_ENTRY))
        sig_obj = json.loads(zf.read(LVX_SIGNATURE_ENTRY))

    # 1) Mutate manifest version without re-signing.
    tampered_manifest = dict(manifest_obj)
    tampered_manifest["version"] = "9.9.9"
    arc_tampered_manifest = tmp_path / "tampered_manifest.lvx"
    _rewrite_zip(
        good_arc,
        arc_tampered_manifest,
        replacements={
            LVX_MANIFEST_ENTRY: json.dumps(
                tampered_manifest, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        },
    )
    with pytest.raises(LvxSignatureError):
        verify_lvx(arc_tampered_manifest, verifier=verifier)

    # 2) Corrupt signature bytes in LVX-SIGNATURE.json.
    bad_sig = dict(sig_obj)
    raw_sig = bytearray(base64.b64decode(sig_obj["signature"], validate=True))
    raw_sig[-1] ^= 0xFF
    bad_sig["signature"] = base64.b64encode(bytes(raw_sig)).decode("ascii")
    arc_bad_sig = tmp_path / "bad_sig.lvx"
    _rewrite_zip(
        good_arc,
        arc_bad_sig,
        replacements={
            LVX_SIGNATURE_ENTRY: json.dumps(bad_sig, sort_keys=True, separators=(",", ":")).encode(
                "utf-8"
            )
        },
    )
    with pytest.raises(LvxSignatureError):
        verify_lvx(arc_bad_sig, verifier=verifier)

    # 3) Mutate signed_at metadata without re-signing (signing payload binds signed_at).
    tampered_ts = dict(sig_obj)
    tampered_ts["signed_at"] = "2099-01-01T00:00:00Z"
    arc_tampered_ts = tmp_path / "tampered_ts.lvx"
    _rewrite_zip(
        good_arc,
        arc_tampered_ts,
        replacements={
            LVX_SIGNATURE_ENTRY: json.dumps(
                tampered_ts, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        },
    )
    with pytest.raises(LvxSignatureError):
        verify_lvx(arc_tampered_ts, verifier=verifier)

    # 4) Unsigned archive with tampered content_sha256 raises LvxTamperError.
    unsigned_arc = tmp_path / "unsigned_good.lvx"
    pack_lvx(src, unsigned_arc, allow_unsigned=True)
    bad_hash_manifest = dict(manifest_obj)
    bad_hash_manifest["content_sha256"] = "0" * 64
    arc_bad_content_hash = tmp_path / "bad_content_hash.lvx"
    _rewrite_zip(
        unsigned_arc,
        arc_bad_content_hash,
        replacements={
            LVX_MANIFEST_ENTRY: json.dumps(
                bad_hash_manifest, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        },
    )
    with pytest.raises(LvxTamperError):
        verify_lvx(arc_bad_content_hash, require_signature=False)


def test_verify_rejects_missing_declared_file(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "missing_file_src")
    signer = HmacSha256LvxSigner("k1", b"missing-file-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"missing-file-key")

    good_arc = tmp_path / "good.lvx"
    missing_arc = tmp_path / "missing.lvx"
    pack_lvx(src, good_arc, signer=signer)
    _rewrite_zip(good_arc, missing_arc, removals={"app/assets/greeting.txt"})

    with pytest.raises(LvxTamperError, match="missing"):
        verify_lvx(missing_arc, verifier=verifier)


# ---------------------------------------------------------------------------
# 7. Security checks: symlink escape, zip-slip, absolute path, symlink entry,
#    unlisted extra file, duplicate entries, zip-bomb limits, unpack safety
# ---------------------------------------------------------------------------


def test_pack_refuses_symlink_escapes_and_symlinks(tmp_path: Path) -> None:
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("do-not-exfiltrate\n", encoding="utf-8")

    src_escape = _write_sample_app(tmp_path / "escape_app")
    os.symlink(outside_secret, src_escape / "leak.txt")

    signer = HmacSha256LvxSigner("k1", b"sym-key")
    out_escape = tmp_path / "escape.lvx"
    with pytest.raises(LvxSecurityError, match="escape"):
        pack_lvx(src_escape, out_escape, signer=signer)
    assert not out_escape.exists()

    # Internal symlinks are also rejected because portable .lvx archives forbid symlink entries.
    src_internal = _write_sample_app(tmp_path / "internal_sym_app")
    os.symlink("app_main.py", src_internal / "alias.py")
    out_internal = tmp_path / "internal.lvx"
    with pytest.raises(LvxSecurityError, match="symlink"):
        pack_lvx(src_internal, out_internal, signer=signer)
    assert not out_internal.exists()


@pytest.mark.parametrize(
    "evil_name",
    [
        "../escape.txt",
        "app/../../escape.txt",
        "/etc/passwd",
        "app//etc/passwd",
        r"app\..\evil.txt",
        "C:/Windows/win.ini",
    ],
)
def test_verify_and_unpack_reject_zip_slip_and_absolute_paths(
    tmp_path: Path,
    evil_name: str,
) -> None:
    src = _write_sample_app(tmp_path / "slip_src")
    signer = HmacSha256LvxSigner("k1", b"slip-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"slip-key")

    good_arc = tmp_path / "good.lvx"
    evil_arc = tmp_path / "evil.lvx"
    pack_lvx(src, good_arc, signer=signer)
    _rewrite_zip(good_arc, evil_arc, additions=[(evil_name, b"pwned")])

    with pytest.raises(LvxSecurityError):
        verify_lvx(evil_arc, verifier=verifier)

    dest = tmp_path / "unpack_dir"
    with pytest.raises(LvxSecurityError):
        unpack_lvx(evil_arc, dest, verifier=verifier)
    assert not dest.exists()
    assert not (tmp_path / "escape.txt").exists()


def test_verify_and_unpack_reject_symlink_entry_inside_zip(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "zipsym_src")
    signer = HmacSha256LvxSigner("k1", b"zipsym-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"zipsym-key")

    good_arc = tmp_path / "good.lvx"
    sym_arc = tmp_path / "symlink_entry.lvx"
    pack_lvx(src, good_arc, signer=signer)

    sym_info = zipfile.ZipInfo(filename="app/evil_link", date_time=LVX_FIXED_ZIP_TIMESTAMP)
    sym_info.create_system = 3
    sym_info.external_attr = (stat.S_IFLNK | 0o777) << 16
    _rewrite_zip(good_arc, sym_arc, additions=[(sym_info, b"/etc/passwd")])

    with pytest.raises(LvxSecurityError, match="symlink"):
        verify_lvx(sym_arc, verifier=verifier)

    dest = tmp_path / "no_sym_dest"
    with pytest.raises(LvxSecurityError, match="symlink"):
        unpack_lvx(sym_arc, dest, verifier=verifier)
    assert not dest.exists()


@pytest.mark.parametrize("extra_entry", ["app/unlisted.py", "extra_root.txt"])
def test_verify_and_unpack_reject_unlisted_extra_file_injected_into_zip(
    tmp_path: Path,
    extra_entry: str,
) -> None:
    src = _write_sample_app(tmp_path / "extra_src")
    signer = HmacSha256LvxSigner("k1", b"extra-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"extra-key")

    good_arc = tmp_path / "good.lvx"
    extra_arc = tmp_path / "extra.lvx"
    pack_lvx(src, good_arc, signer=signer)
    _rewrite_zip(good_arc, extra_arc, additions=[(extra_entry, b"injected")])

    with pytest.raises(LvxSecurityError, match="unlisted"):
        verify_lvx(extra_arc, verifier=verifier)

    dest = tmp_path / "no_extra_dest"
    with pytest.raises(LvxSecurityError, match="unlisted"):
        unpack_lvx(extra_arc, dest, verifier=verifier)
    assert not dest.exists()


def test_verify_rejects_duplicate_zip_entries(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "dup_src")
    signer = HmacSha256LvxSigner("k1", b"dup-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"dup-key")

    good_arc = tmp_path / "good.lvx"
    dup_arc = tmp_path / "dup.lvx"
    pack_lvx(src, good_arc, signer=signer)
    with pytest.warns(UserWarning, match="Duplicate name"):
        _rewrite_zip(good_arc, dup_arc, additions=[("app/app_main.py", b"shadowed\n")])

    with pytest.raises(LvxSecurityError, match="duplicate"):
        verify_lvx(dup_arc, verifier=verifier)


def test_verify_rejects_zip_bomb_uncompressed_limit_and_file_count_limit(tmp_path: Path) -> None:
    big_blob = b"\x00" * (256 * 1024)  # 256 KiB of zeros compresses to < 1 KiB
    src = _write_sample_app(
        tmp_path / "bomb_src",
        extra_files={
            "app_main.py": "def create():\n    return None\n",
            "assets/zero.bin": big_blob,
        },
    )
    signer = HmacSha256LvxSigner("k1", b"bomb-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"bomb-key")
    bomb_arc = tmp_path / "bomb.lvx"
    pack_lvx(src, bomb_arc, signer=signer)

    # Archive itself is tiny on disk, but uncompressed payload exceeds limit.
    assert bomb_arc.stat().st_size < 16_384

    with pytest.raises(LvxSecurityError, match="uncompressed|limit|size"):
        verify_lvx(bomb_arc, verifier=verifier, max_uncompressed_bytes=64 * 1024)

    dest = tmp_path / "no_bomb_dest"
    with pytest.raises(LvxSecurityError, match="uncompressed|limit|size"):
        unpack_lvx(bomb_arc, dest, verifier=verifier, max_uncompressed_bytes=64 * 1024)
    assert not dest.exists()

    # File count limit exceeded.
    with pytest.raises(LvxSecurityError, match="file count|limit|entries"):
        verify_lvx(bomb_arc, verifier=verifier, max_files=2)


def test_unpack_destination_safety_non_empty_overwrite_and_symlink(tmp_path: Path) -> None:
    src = _write_sample_app(tmp_path / "dest_src")
    signer = HmacSha256LvxSigner("k1", b"dest-key")
    verifier = HmacSha256LvxVerifier.from_key("k1", b"dest-key")
    arc = tmp_path / "dest.lvx"
    pack_lvx(src, arc, signer=signer)

    # Existing non-empty dir refused unless overwrite=True.
    existing = tmp_path / "existing_dir"
    existing.mkdir()
    sentinel = existing / "keep_me.txt"
    sentinel.write_text("precious\n", encoding="utf-8")

    with pytest.raises(LvxArchiveError, match="not empty"):
        unpack_lvx(arc, existing, verifier=verifier)
    assert sentinel.read_text(encoding="utf-8") == "precious\n"

    # overwrite=True atomically replaces contents.
    unpack_lvx(arc, existing, verifier=verifier, overwrite=True)
    assert not sentinel.exists()
    assert compute_app_content_hash(existing) == compute_app_content_hash(src)

    # Symlink destination refused fail-closed.
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    sym_dest = tmp_path / "sym_dest"
    os.symlink(real_target, sym_dest)
    with pytest.raises(LvxSecurityError, match="symlink"):
        unpack_lvx(arc, sym_dest, verifier=verifier)


def test_round_trip_process_lane_app_without_entrypoint(tmp_path: Path) -> None:
    app_dir = tmp_path / "polyglot_app"
    app_dir.mkdir()
    (app_dir / "app.toml").write_text(
        'app_id = "dev.luvatrix.rust_demo"\n'
        'protocol_version = "3"\n'
        'version = "0.5.0"\n'
        'platform_support = ["macos", "linux"]\n'
        'required_capabilities = ["window.write", "storage.app"]\n'
        'optional_capabilities = ["ai.sample"]\n'
        "\n"
        "[runtime]\n"
        'kind = "process"\n'
        'command = ["./bin/rust-demo"]\n',
        encoding="utf-8",
    )
    bin_path = app_dir / "bin" / "rust-demo"
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    bin_path.write_bytes(b"#!/bin/sh\necho hi\n")
    if os.name == "posix":
        os.chmod(bin_path, 0o755)

    signer = HmacSha256LvxSigner("poly-k1", b"polyglot-secret")
    verifier = HmacSha256LvxVerifier.from_key("poly-k1", b"polyglot-secret")
    arc = tmp_path / "rust_demo.lvx"
    pack_res = pack_lvx(app_dir, arc, signer=signer)
    assert pack_res.manifest.app_id == "dev.luvatrix.rust_demo"
    assert pack_res.manifest.version == "0.5.0"
    assert pack_res.manifest.platform_support == ("macos", "linux")
    assert pack_res.manifest.optional_capabilities == ("ai.sample",)

    dest = tmp_path / "unpacked_polyglot"
    unpack_lvx(arc, dest, verifier=verifier)
    assert compute_app_content_hash(dest) == compute_app_content_hash(app_dir)


def test_inspect_and_verify_reject_corrupt_zip_and_unsupported_format_version(tmp_path: Path) -> None:
    missing_path = tmp_path / "does_not_exist.lvx"
    with pytest.raises(LvxArchiveError):
        inspect_lvx(missing_path)
    with pytest.raises(LvxArchiveError):
        verify_lvx(missing_path)

    corrupt_path = tmp_path / "not_a_zip.lvx"
    corrupt_path.write_bytes(b"not a valid zip archive")
    with pytest.raises(LvxArchiveError):
        inspect_lvx(corrupt_path)
    with pytest.raises(LvxArchiveError):
        verify_lvx(corrupt_path)

    src = _write_sample_app(tmp_path / "fmt_src")
    unsigned = tmp_path / "unsigned.lvx"
    pack_lvx(src, unsigned, allow_unsigned=True)
    with zipfile.ZipFile(unsigned, "r") as zf:
        manifest_obj = json.loads(zf.read(LVX_MANIFEST_ENTRY))

    bad_fmt = dict(manifest_obj)
    bad_fmt["format_version"] = 99
    bad_fmt_arc = tmp_path / "bad_fmt.lvx"
    _rewrite_zip(
        unsigned,
        bad_fmt_arc,
        replacements={
            LVX_MANIFEST_ENTRY: json.dumps(bad_fmt, sort_keys=True, separators=(",", ":")).encode("utf-8")
        },
    )
    with pytest.raises(LvxArchiveError, match="format_version"):
        inspect_lvx(bad_fmt_arc)
    with pytest.raises(LvxArchiveError, match="format_version"):
        verify_lvx(bad_fmt_arc, require_signature=False)

