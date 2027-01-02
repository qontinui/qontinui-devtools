"""
Comprehensive tests for the security analyzer.

Tests cover all vulnerability types with both positive and negative cases,
false positive handling, severity classification, and remediation suggestions.
"""

import os
import tempfile
import textwrap
from collections.abc import Generator
from pathlib import Path

import pytest
from qontinui_devtools.security import SecurityAnalyzer, Severity, VulnerabilityType


@pytest.fixture
def analyzer() -> SecurityAnalyzer:
    """Create a security analyzer instance."""
    return SecurityAnalyzer()


@pytest.fixture
def temp_dir() -> Generator[Path, None, None]:
    """Create a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


# SQL Injection Tests


def test_sql_injection_string_concatenation(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of SQL injection via string concatenation."""
    code = """
import sqlite3

def get_user(user_id):
    conn = sqlite3.connect('db.sqlite')
    cursor = conn.cursor()
    query = "SELECT * FROM users WHERE id = " + user_id
    cursor.execute(query)
    return cursor.fetchone()
"""
    file_path = temp_dir / "sql_concat.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    assert len(vulns) > 0
    sql_vulns = [v for v in vulns if v.type == VulnerabilityType.SQL_INJECTION]
    assert len(sql_vulns) == 1
    assert sql_vulns[0].severity == Severity.CRITICAL
    assert "parameterized queries" in sql_vulns[0].remediation.lower()
    assert sql_vulns[0].cwe_id == "CWE-89"


def test_sql_injection_fstring(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of SQL injection via f-strings."""
    code = """
import sqlite3

def get_user(username):
    conn = sqlite3.connect('db.sqlite')
    cursor = conn.cursor()
    cursor.execute(f"SELECT * FROM users WHERE name = '{username}'")
    return cursor.fetchone()
"""
    file_path = temp_dir / "sql_fstring.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    sql_vulns = [v for v in vulns if v.type == VulnerabilityType.SQL_INJECTION]
    assert len(sql_vulns) == 1
    assert sql_vulns[0].severity == Severity.CRITICAL


def test_sql_injection_format(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of SQL injection via .format()."""
    code = """
import sqlite3

def get_user(email):
    conn = sqlite3.connect('db.sqlite')
    cursor = conn.cursor()
    query = "SELECT * FROM users WHERE email = '{}'".format(email)
    cursor.execute(query)
    return cursor.fetchone()
"""
    file_path = temp_dir / "sql_format.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    sql_vulns = [v for v in vulns if v.type == VulnerabilityType.SQL_INJECTION]
    assert len(sql_vulns) == 1


def test_sql_safe_parameterized_query(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that safe parameterized queries are not flagged."""
    code = """
import sqlite3

def get_user(user_id):
    conn = sqlite3.connect('db.sqlite')
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    return cursor.fetchone()
"""
    file_path = temp_dir / "sql_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    sql_vulns = [v for v in vulns if v.type == VulnerabilityType.SQL_INJECTION]
    assert len(sql_vulns) == 0


def test_sql_static_query(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that static SQL queries are not flagged."""
    code = """
import sqlite3

def get_all_users():
    conn = sqlite3.connect('db.sqlite')
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM users")
    return cursor.fetchall()
"""
    file_path = temp_dir / "sql_static.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    sql_vulns = [v for v in vulns if v.type == VulnerabilityType.SQL_INJECTION]
    assert len(sql_vulns) == 0


# Command Injection Tests


def test_command_injection_os_system(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of command injection via os.system."""
    code = """
import os

def backup_file(filename):
    os.system("cp " + filename + " /backup/")
"""
    file_path = temp_dir / "cmd_os_system.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    cmd_vulns = [v for v in vulns if v.type == VulnerabilityType.COMMAND_INJECTION]
    assert len(cmd_vulns) == 1
    assert cmd_vulns[0].severity == Severity.CRITICAL
    assert "subprocess.run()" in cmd_vulns[0].remediation
    assert cmd_vulns[0].cwe_id == "CWE-78"


def test_command_injection_subprocess_shell_true(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of command injection with shell=True."""
    code = """
import subprocess

def ping_host(host):
    subprocess.run(f"ping -c 1 {host}", shell=True)
"""
    file_path = temp_dir / "cmd_shell_true.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    cmd_vulns = [v for v in vulns if v.type == VulnerabilityType.COMMAND_INJECTION]
    assert len(cmd_vulns) == 1
    assert cmd_vulns[0].severity == Severity.CRITICAL
    assert "shell=True" in cmd_vulns[0].description


@pytest.mark.parametrize(
    ("argument", "severities"),
    [
        ('f"--file={arg}"', [Severity.HIGH]),
        ('"--file=" + arg', [Severity.HIGH]),
        # What the analyzer recommends in place of shell=True
        ("arg", []),
    ],
)
def test_command_injection_subprocess_list_dynamic(
    analyzer: SecurityAnalyzer,
    temp_dir: Path,
    argument: str,
    severities: list[Severity],
) -> None:
    """Test detection of command injection with dynamic list arguments."""
    code = f"""
import subprocess

def run_command(arg):
    subprocess.run(["ls", "-l", {argument}])
"""
    file_path = temp_dir / "cmd_list_dynamic.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    # HIGH and not CRITICAL, because no shell interprets the arguments
    cmd_vulns = [v for v in vulns if v.type == VulnerabilityType.COMMAND_INJECTION]
    assert [v.severity for v in cmd_vulns] == severities


def test_command_safe_subprocess(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that safe subprocess calls are not flagged."""
    code = """
import subprocess

def list_directory():
    subprocess.run(["ls", "-l", "/home"])
"""
    file_path = temp_dir / "cmd_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    cmd_vulns = [v for v in vulns if v.type == VulnerabilityType.COMMAND_INJECTION]
    assert len(cmd_vulns) == 0


def test_command_subprocess_shell_false(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that subprocess with shell=False and static args is safe."""
    code = """
import subprocess

def git_status():
    subprocess.run(["git", "status"], shell=False)
"""
    file_path = temp_dir / "cmd_safe_shell_false.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    cmd_vulns = [v for v in vulns if v.type == VulnerabilityType.COMMAND_INJECTION]
    assert len(cmd_vulns) == 0


# Path Traversal Tests


def test_path_traversal_open(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of path traversal via open()."""
    code = """
def read_file(filename):
    with open("/data/" + filename, "r") as f:
        return f.read()
"""
    file_path = temp_dir / "path_open.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    path_vulns = [v for v in vulns if v.type == VulnerabilityType.PATH_TRAVERSAL]
    assert len(path_vulns) == 1
    assert path_vulns[0].severity == Severity.HIGH
    assert "os.path.abspath()" in path_vulns[0].remediation
    assert path_vulns[0].cwe_id == "CWE-22"


def test_path_traversal_os_remove(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of path traversal via os.remove()."""
    code = """
import os

def delete_file(filename):
    os.remove(f"/tmp/{filename}")
"""
    file_path = temp_dir / "path_remove.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    path_vulns = [v for v in vulns if v.type == VulnerabilityType.PATH_TRAVERSAL]
    assert len(path_vulns) == 1


def test_path_safe_static(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that static paths are not flagged."""
    code = """
def read_config():
    with open("/etc/config.ini", "r") as f:
        return f.read()
"""
    file_path = temp_dir / "path_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    path_vulns = [v for v in vulns if v.type == VulnerabilityType.PATH_TRAVERSAL]
    assert len(path_vulns) == 0


# Hardcoded Secrets Tests


def test_hardcoded_password(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of hardcoded passwords."""
    code = """
DATABASE_CONFIG = {
    "host": "localhost",
    "user": "admin",
    "password": "SuperSecret123!"
}
"""
    file_path = temp_dir / "secret_password.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    secret_vulns = [v for v in vulns if v.type == VulnerabilityType.HARDCODED_SECRET]
    assert len(secret_vulns) == 1
    assert secret_vulns[0].severity in [Severity.HIGH, Severity.CRITICAL]
    assert "environment variables" in secret_vulns[0].remediation.lower()
    assert secret_vulns[0].cwe_id == "CWE-798"


def test_hardcoded_api_key(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of hardcoded API keys."""
    # Built here, so that no secret scanner takes this file's text for a key
    key = "".join(f"{i:02x}" for i in range(16))
    code = f"""
API_KEY = "{key}"
"""
    file_path = temp_dir / "secret_api_key.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    secret_vulns = [v for v in vulns if v.type == VulnerabilityType.HARDCODED_SECRET]
    assert len(secret_vulns) == 1
    assert secret_vulns[0].severity == Severity.CRITICAL


def test_hardcoded_aws_key(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of hardcoded AWS keys."""
    code = """
AWS_ACCESS_KEY = "AKIAIOSFODNN7EXAMPLE"
"""
    file_path = temp_dir / "secret_aws.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    secret_vulns = [v for v in vulns if v.type == VulnerabilityType.HARDCODED_SECRET]
    assert len(secret_vulns) == 1


def test_hardcoded_secret_false_positive_example(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that example/placeholder secrets are not flagged."""
    code = """
# Example configuration - replace with your actual values
password = "your_password_here"
api_key = "example_api_key"
"""
    file_path = temp_dir / "secret_false_positive.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    secret_vulns = [v for v in vulns if v.type == VulnerabilityType.HARDCODED_SECRET]
    assert len(secret_vulns) == 0


def test_safe_env_variable_usage(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that environment variable usage is not flagged."""
    code = """
import os

password = os.environ.get("DATABASE_PASSWORD")
api_key = os.getenv("API_KEY")
"""
    file_path = temp_dir / "secret_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    secret_vulns = [v for v in vulns if v.type == VulnerabilityType.HARDCODED_SECRET]
    assert len(secret_vulns) == 0


# Insecure Deserialization Tests


def test_insecure_deserialization_pickle(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of insecure pickle.loads."""
    code = """
import pickle

def load_data(data):
    return pickle.loads(data)
"""
    file_path = temp_dir / "deser_pickle.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    deser_vulns = [
        v for v in vulns if v.type == VulnerabilityType.INSECURE_DESERIALIZATION
    ]
    assert len(deser_vulns) == 1
    assert deser_vulns[0].severity == Severity.CRITICAL
    assert "JSON" in deser_vulns[0].remediation
    assert deser_vulns[0].cwe_id == "CWE-502"


def test_insecure_deserialization_yaml(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of insecure yaml.load."""
    code = """
import yaml

def load_config(config_str):
    return yaml.load(config_str)
"""
    file_path = temp_dir / "deser_yaml.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    deser_vulns = [
        v for v in vulns if v.type == VulnerabilityType.INSECURE_DESERIALIZATION
    ]
    assert len(deser_vulns) == 1
    assert "safe_load" in deser_vulns[0].remediation.lower()


def test_insecure_deserialization_eval(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of eval with user input."""
    code = """
def calculate(expression):
    return eval(expression)
"""
    file_path = temp_dir / "deser_eval.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    deser_vulns = [
        v for v in vulns if v.type == VulnerabilityType.INSECURE_DESERIALIZATION
    ]
    assert len(deser_vulns) == 1
    assert "ast.literal_eval()" in deser_vulns[0].remediation


def test_insecure_deserialization_exec(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test detection of exec with user input."""
    code = """
def run_code(code_str):
    exec(code_str)
"""
    file_path = temp_dir / "deser_exec.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    deser_vulns = [
        v for v in vulns if v.type == VulnerabilityType.INSECURE_DESERIALIZATION
    ]
    assert len(deser_vulns) == 1


def test_safe_yaml_safeloader(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that yaml.safe_load is not flagged."""
    code = """
import yaml

def load_config(config_str):
    return yaml.safe_load(config_str)
"""
    file_path = temp_dir / "deser_safe_yaml.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    deser_vulns = [
        v for v in vulns if v.type == VulnerabilityType.INSECURE_DESERIALIZATION
    ]
    assert len(deser_vulns) == 0


def test_safe_yaml_explicit_safeloader(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that yaml.load with SafeLoader is not flagged."""
    code = """
import yaml

def load_config(config_str):
    return yaml.load(config_str, Loader=yaml.SafeLoader)
"""
    file_path = temp_dir / "deser_safe_yaml2.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    deser_vulns = [
        v for v in vulns if v.type == VulnerabilityType.INSECURE_DESERIALIZATION
    ]
    assert len(deser_vulns) == 0


# Weak Cryptography Tests


def test_weak_crypto_md5(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of MD5 usage."""
    code = """
import hashlib

def hash_password(password):
    return hashlib.md5(password.encode()).hexdigest()
"""
    file_path = temp_dir / "crypto_md5.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    crypto_vulns = [v for v in vulns if v.type == VulnerabilityType.WEAK_CRYPTO]
    assert len(crypto_vulns) == 1
    assert crypto_vulns[0].severity == Severity.MEDIUM
    assert "SHA-256" in crypto_vulns[0].remediation
    assert crypto_vulns[0].cwe_id == "CWE-328"


def test_weak_crypto_sha1(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of SHA1 usage."""
    code = """
import hashlib

def hash_data(data):
    return hashlib.sha1(data.encode()).hexdigest()
"""
    file_path = temp_dir / "crypto_sha1.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    crypto_vulns = [v for v in vulns if v.type == VulnerabilityType.WEAK_CRYPTO]
    assert len(crypto_vulns) == 1


@pytest.mark.parametrize(
    ("code", "algorithm"),
    [
        ("from Crypto.Hash import MD5\n\nMD5.new(data)\n", "MD5"),
        ("from Cryptodome.Hash import SHA1 as S\n\nS.new(data)\n", "SHA1"),
        ("from Crypto.Hash import *\n\nMD5.new(data)\n", "MD5"),
        (
            "from cryptography.hazmat.primitives import hashes\n\nhashes.SHA1()\n",
            "SHA1",
        ),
        ("from cryptography.hazmat.primitives.hashes import MD5\n\nMD5()\n", "MD5"),
    ],
)
def test_weak_hash_outside_hashlib(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str, algorithm: str
) -> None:
    """Test that a weak hash of another package is reported."""
    file_path = temp_dir / "weak_hash.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    assert [(v.description, v.severity, v.cwe_id) for v in vulns] == [
        (
            f"Use of weak cryptographic algorithm: {algorithm}",
            Severity.MEDIUM,
            "CWE-328",
        )
    ]


@pytest.mark.parametrize(
    "use",
    [
        "hmac.HMAC(key, hashes.SHA1())",
        "hmac.HMAC(key, algorithm=hashes.MD5())",
        "HOTP(key, 6, hashes.SHA1())",
        "TOTP(key, 6, hashes.SHA1(), 30)",
        "padding.OAEP(padding.MGF1(hashes.SHA1()), hashes.SHA1(), None)",
    ],
)
def test_hash_of_a_keyed_construction_is_not_reported(
    analyzer: SecurityAnalyzer, temp_dir: Path, use: str
) -> None:
    """Test that a hash is left alone where collisions in it do not matter."""
    file_path = temp_dir / "keyed_hash.py"
    file_path.write_text(
        "from cryptography.hazmat.primitives import hashes, hmac\n"
        "from cryptography.hazmat.primitives.asymmetric import padding\n"
        "from cryptography.hazmat.primitives.twofactor.hotp import HOTP\n"
        "from cryptography.hazmat.primitives.twofactor.totp import TOTP\n\n"
        f"{use}\n"
    )

    assert analyzer.analyze_file(str(file_path)) == []


def test_parameter_named_like_a_keyed_construction_hides_nothing(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that only the imported HMAC exempts the hash it is given."""
    file_path = temp_dir / "shadowed.py"
    file_path.write_text(
        "from cryptography.hazmat.primitives import hashes\n"
        "from cryptography.hazmat.primitives.hmac import HMAC\n\n"
        "def f(HMAC):\n"
        "    HMAC(key, hashes.SHA1())\n"
    )

    vulns = analyzer.analyze_file(str(file_path))

    assert [v.type for v in vulns] == [VulnerabilityType.WEAK_CRYPTO]


def test_hash_of_a_signature_is_reported(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that a weak hash is reported where collisions in it matter."""
    file_path = temp_dir / "signature.py"
    file_path.write_text(
        "from cryptography.hazmat.primitives import hashes\n\n"
        "key.sign(data, scheme, hashes.SHA1())\n"
    )

    vulns = analyzer.analyze_file(str(file_path))

    assert [v.type for v in vulns] == [VulnerabilityType.WEAK_CRYPTO]


@pytest.mark.parametrize(
    "code",
    [
        "from Crypto.Hash import SHA256\n\nSHA256.new(data)\n",
        "from Crypto.Hash import MD5\n\ndef digest(MD5):\n    return MD5.new()\n",
        "MD5.new(data)\n",
    ],
)
def test_other_hash_calls_are_not_reported(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str
) -> None:
    """Test that a strong hash, a parameter and an unknown name are left alone."""
    file_path = temp_dir / "other_hash.py"
    file_path.write_text(code)

    assert analyzer.analyze_file(str(file_path)) == []


@pytest.mark.parametrize(
    ("code", "cipher", "severity"),
    [
        ("from Crypto.Cipher import DES\n\nDES.new(key)\n", "DES", Severity.HIGH),
        ("from Cryptodome.Cipher import DES as D\n\nD.new(key)\n", "DES", Severity.HIGH),
        ("from Crypto.Cipher import ARC2\n\nARC2.new(key)\n", "RC2", Severity.HIGH),
        (
            "import Crypto.Cipher.ARC4\n\nCrypto.Cipher.ARC4.new(key)\n",
            "RC4",
            Severity.HIGH,
        ),
        ("from Crypto.Cipher import DES3\n\nDES3.new(key)\n", "3DES", Severity.MEDIUM),
        (
            "from Crypto.Cipher import Blowfish\n\nBlowfish.new(key)\n",
            "Blowfish",
            Severity.MEDIUM,
        ),
        ("from Crypto.Cipher import CAST\n\nCAST.new(key)\n", "CAST", Severity.MEDIUM),
    ],
)
def test_weak_cipher(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str, cipher: str, severity: Severity
) -> None:
    """Test that each weak cipher of PyCryptodome is reported for what is wrong with it."""
    file_path = temp_dir / "weak_cipher.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    crypto_vulns = [v for v in vulns if v.type == VulnerabilityType.WEAK_CRYPTO]
    assert [(v.description, v.severity, v.cwe_id) for v in crypto_vulns] == [
        (f"Use of weak cipher: {cipher}", severity, "CWE-327")
    ]
    fault = "is broken" if severity == Severity.HIGH else "is deprecated"
    assert crypto_vulns[0].remediation.startswith(f"{cipher} {fault}: ")
    assert "AES-256-GCM" in crypto_vulns[0].remediation


@pytest.mark.parametrize("module", ["ARC2", "ARC4", "Blowfish", "CAST", "DES", "DES3"])
def test_weak_cipher_star_import(
    analyzer: SecurityAnalyzer, temp_dir: Path, module: str
) -> None:
    """Test that a weak cipher is reported after a star import."""
    file_path = temp_dir / "star_cipher.py"
    file_path.write_text(f"from Crypto.Cipher import *\n\n{module}.new(key)\n")

    vulns = analyzer.analyze_file(str(file_path))

    assert [v.type for v in vulns] == [VulnerabilityType.WEAK_CRYPTO]


@pytest.mark.parametrize("package", ["primitives", "decrepit"])
@pytest.mark.parametrize(
    ("name", "cipher"),
    [
        ("ARC4", "RC4"),
        ("Blowfish", "Blowfish"),
        ("CAST5", "CAST"),
        ("IDEA", "IDEA"),
        ("RC2", "RC2"),
        ("TripleDES", "3DES"),
    ],
)
def test_weak_cipher_of_cryptography(
    analyzer: SecurityAnalyzer, temp_dir: Path, package: str, name: str, cipher: str
) -> None:
    """Test that the weak ciphers of the cryptography package are reported."""
    file_path = temp_dir / "weak_cipher.py"
    file_path.write_text(
        f"from cryptography.hazmat.{package}.ciphers import algorithms\n\n"
        f"algorithms.{name}(key)\n"
    )

    vulns = analyzer.analyze_file(str(file_path))

    assert [v.description for v in vulns] == [f"Use of weak cipher: {cipher}"]


@pytest.mark.parametrize(
    ("name", "cipher"),
    [
        ("DES", "DES"),
        ("arc2", "RC2"),
        ("ARC4", "RC4"),
        ("rc4", "RC4"),
        ("3des", "3DES"),
        ("des3", "3DES"),
        ("TripleDES", "3DES"),
        ("blowfish", "Blowfish"),
        ("cast5", "CAST"),
    ],
)
def test_weak_cipher_by_name(
    analyzer: SecurityAnalyzer, temp_dir: Path, name: str, cipher: str
) -> None:
    """Test that a weak cipher is reported where a string names it."""
    file_path = temp_dir / "named_cipher.py"
    file_path.write_text(f"cipher = openssl.cipher({name!r})\n")

    vulns = analyzer.analyze_file(str(file_path))

    assert [(v.description, v.severity, v.cwe_id) for v in vulns] == [
        (
            f"Weak cryptographic algorithm specified: {cipher}",
            Severity.MEDIUM,
            "CWE-327",
        )
    ]


@pytest.mark.parametrize(
    ("code", "lines"),
    [
        ("def f(DES):\n    DES.new(1)\n", []),
        ("def f():\n    DES = make()\n    DES.new(1)\n", []),
        ("def f():\n    class DES: ...\n    DES.new(1)\n", []),
        ("def f(DES):\n    def g():\n        DES.new(1)\n", []),
        ("f = lambda DES: DES.new(1)\n", []),
        ("x = [DES.new(1) for DES in ciphers]\n", []),
        (
            "def f():\n    DES = 1\n    def g():\n        nonlocal DES\n"
            "        DES = make()\n        DES.new(1)\n",
            [],
        ),
        ("def f(DES):\n    pass\n\nDES.new(key)\n", [6]),
        ("def f():\n    x = [DES for DES in y]\n    DES.new(key)\n", [5]),
        ("def f(x=lambda DES: 1):\n    DES.new(key)\n", [4]),
        ("def f(DES=DES.new(key)):\n    pass\n", [3]),
        ("def f():\n    global DES\n    DES = DES.new(key)\n", [5]),
        (
            "def f():\n    try:\n        from Crypto.Cipher import DES\n"
            "    except ImportError:\n        DES = None\n    DES.new(key)\n",
            [8],
        ),
    ],
)
def test_weak_cipher_hidden_by_local_name(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str, lines: list[int]
) -> None:
    """Test that a parameter or local variable is not taken for the imported cipher."""
    file_path = temp_dir / "local_cipher.py"
    file_path.write_text("from Crypto.Cipher import DES\n\n" + code)

    vulns = analyzer.analyze_file(str(file_path))

    assert [v.line_number for v in vulns] == lines


@pytest.mark.parametrize(
    "code",
    [
        "from Crypto.Cipher import AES\n\nAES.new(key, AES.MODE_GCM)\n",
        "from .ciphers import DES\n\nDES.new(key)\n",
        "kind = 'cast'\nnote = 'idea'\nversion = 'rc2'\n",
        "from Crypto.Cipher import DES\n\nsize = len(DES.key_size)\n",
        "from cryptography.hazmat.primitives.ciphers import algorithms\n\n"
        "algorithms.AES(key)\n",
    ],
)
def test_other_cipher_calls(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str
) -> None:
    """Test that strong ciphers and other modules are not reported."""
    file_path = temp_dir / "other_cipher.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    assert [v for v in vulns if v.type == VulnerabilityType.WEAK_CRYPTO] == []


def test_safe_crypto_sha256(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that SHA-256 is not flagged."""
    code = """
import hashlib

def hash_data(data):
    return hashlib.sha256(data.encode()).hexdigest()
"""
    file_path = temp_dir / "crypto_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    crypto_vulns = [v for v in vulns if v.type == VulnerabilityType.WEAK_CRYPTO]
    assert len(crypto_vulns) == 0


@pytest.mark.parametrize(
    "code",
    [
        "import hashlib\nhashlib.md5(data, usedforsecurity=False).hexdigest()\n",
        "from hashlib import md5\nmd5(data, usedforsecurity=False)\n",
        "import hashlib\nhashlib.new('md5', data, usedforsecurity=False)\n",
    ],
)
def test_hash_declared_not_for_security(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str
) -> None:
    """Test that usedforsecurity=False is taken at its word."""
    file_path = temp_dir / "checksum.py"
    file_path.write_text(code)

    assert analyzer.analyze_file(str(file_path)) == []


@pytest.mark.parametrize(
    "code",
    [
        "import hashlib\ncache_hash = hashlib.md5(image_data).hexdigest()\n",
        "import hashlib\nhashlib.md5(data, usedforsecurity=True)\n",
        "import hashlib as h\nh.sha1(data)\n",
        "from hashlib import md5 as digest\ndigest(password)\n",
        "import hashlib\nhashlib.new('md5', data)\n",
        "from hashlib import *\nmd5(data)\n",
    ],
)
def test_undeclared_weak_hash(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str
) -> None:
    """Test that neither names nor import style hide a weak hash."""
    file_path = temp_dir / "weak_hash.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))
    assert [v.type for v in vulns] == [VulnerabilityType.WEAK_CRYPTO]


# SSRF Tests


def test_ssrf_requests_get(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of SSRF via requests.get with user input."""
    code = """
import requests

def fetch_url(url):
    response = requests.get(url)
    return response.text
"""
    file_path = temp_dir / "ssrf_requests.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    ssrf_vulns = [v for v in vulns if v.type == VulnerabilityType.SSRF]
    assert len(ssrf_vulns) == 1
    assert ssrf_vulns[0].severity == Severity.HIGH
    assert "allowlist" in ssrf_vulns[0].remediation.lower()
    assert ssrf_vulns[0].cwe_id == "CWE-918"


def test_ssrf_urllib(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of SSRF via urllib."""
    code = """
import urllib.request

def fetch_data(url):
    response = urllib.request.urlopen(url)
    return response.read()
"""
    file_path = temp_dir / "ssrf_urllib.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    ssrf_vulns = [v for v in vulns if v.type == VulnerabilityType.SSRF]
    assert len(ssrf_vulns) == 1


def test_ssrf_fstring_url(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of SSRF with f-string URL."""
    code = """
import requests

def get_user_profile(user_id):
    url = f"https://api.example.com/users/{user_id}"
    return requests.get(url).json()
"""
    file_path = temp_dir / "ssrf_fstring.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    ssrf_vulns = [v for v in vulns if v.type == VulnerabilityType.SSRF]
    assert len(ssrf_vulns) == 1


def test_safe_ssrf_static_url(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that static URLs are not flagged."""
    code = """
import requests

def get_api_status():
    response = requests.get("https://api.example.com/status")
    return response.json()
"""
    file_path = temp_dir / "ssrf_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    ssrf_vulns = [v for v in vulns if v.type == VulnerabilityType.SSRF]
    assert len(ssrf_vulns) == 0


# XXE Tests


def test_xxe_etree_parse(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of XXE via xml.etree.ElementTree.parse."""
    code = """
import xml.etree.ElementTree as ET

def parse_xml(xml_file):
    tree = ET.parse(xml_file)
    return tree.getroot()
"""
    file_path = temp_dir / "xxe_etree.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    xxe_vulns = [v for v in vulns if v.type == VulnerabilityType.XXE]
    assert len(xxe_vulns) == 1
    assert xxe_vulns[0].severity == Severity.HIGH
    assert "XMLParser" in xxe_vulns[0].remediation
    assert xxe_vulns[0].cwe_id == "CWE-611"


def test_xxe_etree_fromstring(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of XXE via xml.etree.ElementTree.fromstring."""
    code = """
import xml.etree.ElementTree as ET

def parse_xml_string(xml_str):
    root = ET.fromstring(xml_str)
    return root
"""
    file_path = temp_dir / "xxe_fromstring.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    xxe_vulns = [v for v in vulns if v.type == VulnerabilityType.XXE]
    assert len(xxe_vulns) == 1


def test_xxe_lxml(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test detection of XXE via lxml."""
    code = """
from lxml import etree

def parse_xml(xml_str):
    root = etree.fromstring(xml_str)
    return root
"""
    file_path = temp_dir / "xxe_lxml.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    xxe_vulns = [v for v in vulns if v.type == VulnerabilityType.XXE]
    assert len(xxe_vulns) == 1


def test_safe_xxe_lxml_secure(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that lxml with resolve_entities=False is not flagged."""
    code = """
from lxml import etree

def parse_xml(xml_str):
    parser = etree.XMLParser(resolve_entities=False)
    root = etree.fromstring(xml_str, parser=parser)
    return root
"""
    file_path = temp_dir / "xxe_safe.py"
    file_path.write_text(code)

    vulns = analyzer.analyze_file(str(file_path))

    xxe_vulns = [v for v in vulns if v.type == VulnerabilityType.XXE]
    assert len(xxe_vulns) == 0


@pytest.mark.parametrize(
    ("imports", "call"),
    [
        ("from xml.etree import ElementTree", "ElementTree.parse(f)"),
        ("from xml.etree import ElementTree as ET", "ET.parse(f)"),
        ("from xml.etree.ElementTree import fromstring", "fromstring(f)"),
        ("from xml.dom.minidom import parseString as load", "load(f)"),
        ("import xml.etree.ElementTree", "xml.etree.ElementTree.parse(f)"),
        ("from xml.etree.ElementTree import *", "parse(f)"),
        ("from xml.dom.minidom import *", "parseString(f)"),
        ("import xml.etree.ElementTree as ET", "ET.XML(f)"),
        ("from .compat import etree", "etree.fromstring(f)"),
        ("from .compat import ElementTree", "ElementTree.parse(f)"),
        ("from project.compat import etree as parser", "parser.parse(f)"),
        ("from xml.etree.ElementTree import *", "XML(f)"),
        ("from lxml.etree import *", "XML(f)"),
        (
            "try:\n    import xml.etree.ElementTree as ET\n"
            "except ImportError:\n    import defusedxml.ElementTree as ET",
            "ET.parse(f)",
        ),
    ],
)
def test_xxe_import_styles(
    analyzer: SecurityAnalyzer, temp_dir: Path, imports: str, call: str
) -> None:
    """Test that every way to import a parser is recognized."""
    file_path = temp_dir / "xxe_imports.py"
    file_path.write_text(f"{imports}\n\ntree = {call}\n")

    vulns = analyzer.analyze_file(str(file_path))
    assert [v.type for v in vulns] == [VulnerabilityType.XXE]


@pytest.mark.parametrize(
    ("imports", "call"),
    [
        ("import defusedxml.ElementTree as ET", "ET.parse(f)"),
        ("from defusedxml import ElementTree", "ElementTree.parse(f)"),
        ("from .etree import parse", "parse(f)"),
        ("from json_tools import parse", "parse(f)"),
        ("from defusedxml import ElementTree as etree", "etree.parse(f)"),
        ("from .compat import tools", "tools.parse(f)"),
        ("import lxml.html", "lxml.html.parse(f)"),
        ("from lxml import html", "html.fromstring(f)"),
        ("from json_tools import *", "parse(f)"),
        ("from .xml.etree.ElementTree import *", "parse(f)"),
        ("from xml.dom import *", "parse(f)"),
        (
            "from xml.etree.ElementTree import *\n\ndef parse(f):\n    return f",
            "parse(f)",
        ),
    ],
)
def test_no_xxe_for_other_parsers(
    analyzer: SecurityAnalyzer, temp_dir: Path, imports: str, call: str
) -> None:
    """Test that a parser of another module is not reported."""
    file_path = temp_dir / "other_parser.py"
    file_path.write_text(f"{imports}\n\ntree = {call}\n")

    assert analyzer.analyze_file(str(file_path)) == []


# Directory Analysis Tests


def test_analyze_directory(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test analyzing an entire directory."""
    # Create multiple files with vulnerabilities
    (temp_dir / "vuln1.py").write_text("""
import os
os.system("ls " + user_input)
""")

    (temp_dir / "vuln2.py").write_text("""
password = "SuperSecret123!"
""")

    (temp_dir / "safe.py").write_text("""
def hello():
    print("Hello, world!")
""")

    report = analyzer.analyze_directory(str(temp_dir))

    assert report.total_files_scanned == 3
    assert report.total_vulnerabilities >= 2
    assert report.critical_count >= 1


def test_analyze_directory_recursive(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test recursive directory analysis."""
    subdir = temp_dir / "subdir"
    subdir.mkdir()

    (temp_dir / "file1.py").write_text("print('hello')")
    (subdir / "file2.py").write_text("""
import pickle
pickle.loads(data)
""")

    report = analyzer.analyze_directory(str(temp_dir), recursive=True)

    assert report.total_files_scanned == 2
    assert report.total_vulnerabilities >= 1


def test_analyze_directory_non_recursive(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test non-recursive directory analysis."""
    subdir = temp_dir / "subdir"
    subdir.mkdir()

    (temp_dir / "file1.py").write_text("print('hello')")
    (subdir / "file2.py").write_text("""
import pickle
pickle.loads(data)
""")

    report = analyzer.analyze_directory(str(temp_dir), recursive=False)

    assert report.total_files_scanned == 1


def test_exclude_patterns(temp_dir: Path) -> None:
    """Test excluding files by pattern."""
    (temp_dir / "test_file.py").write_text("""
password = "SuperSecret123!"
""")

    (temp_dir / "main.py").write_text("""
api_key = "sk_live_1234567890abcdefghij"
""")

    analyzer = SecurityAnalyzer(exclude_patterns=["test_*.py"])
    report = analyzer.analyze_directory(str(temp_dir))

    assert report.total_files_scanned == 1
    # Only main.py should be scanned


# Report Tests


def test_security_report_properties(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test SecurityReport properties and methods."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
password = "SuperSecret123!"
import hashlib
hashlib.md5(data)
""")

    report = analyzer.analyze_directory(str(temp_dir))

    assert report.total_vulnerabilities == len(report.vulnerabilities)
    assert isinstance(report.has_critical, bool)
    assert isinstance(report.has_high, bool)


def test_security_report_get_by_severity(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test filtering vulnerabilities by severity."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
import hashlib
hashlib.md5(data)
""")

    report = analyzer.analyze_directory(str(temp_dir))

    critical_vulns = report.get_by_severity(Severity.CRITICAL)
    medium_vulns = report.get_by_severity(Severity.MEDIUM)

    assert all(v.severity == Severity.CRITICAL for v in critical_vulns)
    assert all(v.severity == Severity.MEDIUM for v in medium_vulns)


def test_security_report_get_by_type(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test filtering vulnerabilities by type."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
password = "SuperSecret123!"
""")

    report = analyzer.analyze_directory(str(temp_dir))

    cmd_vulns = report.get_by_type(VulnerabilityType.COMMAND_INJECTION)
    secret_vulns = report.get_by_type(VulnerabilityType.HARDCODED_SECRET)

    assert all(v.type == VulnerabilityType.COMMAND_INJECTION for v in cmd_vulns)
    assert all(v.type == VulnerabilityType.HARDCODED_SECRET for v in secret_vulns)


def test_security_report_to_dict(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test converting report to dictionary."""
    (temp_dir / "vuln.py").write_text("""
password = "SuperSecret123!"
""")

    report = analyzer.analyze_directory(str(temp_dir))
    report_dict = report.to_dict()

    assert isinstance(report_dict, dict)
    assert "vulnerabilities" in report_dict
    assert "total_files_scanned" in report_dict
    assert "critical_count" in report_dict
    assert isinstance(report_dict["vulnerabilities"], list)


def test_vulnerability_to_dict(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test converting vulnerability to dictionary."""
    (temp_dir / "vuln.py").write_text("""
password = "SuperSecret123!"
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))
    assert len(vulns) > 0

    vuln_dict = vulns[0].to_dict()

    assert isinstance(vuln_dict, dict)
    assert "type" in vuln_dict
    assert "severity" in vuln_dict
    assert "file_path" in vuln_dict
    assert "description" in vuln_dict
    assert "remediation" in vuln_dict


def test_severity_comparison() -> None:
    """Test severity level comparison."""
    assert Severity.CRITICAL < Severity.HIGH
    assert Severity.HIGH < Severity.MEDIUM
    assert Severity.MEDIUM < Severity.LOW
    assert Severity.LOW < Severity.INFO

    assert Severity.CRITICAL <= Severity.CRITICAL
    assert Severity.CRITICAL <= Severity.HIGH
    assert Severity.HIGH >= Severity.HIGH
    assert Severity.MEDIUM > Severity.HIGH


def test_vulnerability_str_representation(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test string representation of vulnerability."""
    (temp_dir / "vuln.py").write_text("""
password = "SuperSecret123!"
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))
    assert len(vulns) > 0

    vuln_str = str(vulns[0])
    assert isinstance(vuln_str, str)
    assert vulns[0].severity.value.upper() in vuln_str
    assert vulns[0].file_path in vuln_str


def test_report_str_representation(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test string representation of report."""
    (temp_dir / "vuln.py").write_text("""
password = "SuperSecret123!"
""")

    report = analyzer.analyze_directory(str(temp_dir))
    report_str = str(report)

    assert isinstance(report_str, str)
    assert "Security Analysis Report" in report_str
    assert "Files Scanned" in report_str


# Edge Cases and Error Handling


def test_analyze_nonexistent_file(analyzer: SecurityAnalyzer) -> None:
    """Test analyzing a file that doesn't exist."""
    vulns = analyzer.analyze_file("/nonexistent/file.py")
    assert len(vulns) == 0


def test_analyze_file_with_syntax_error(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test analyzing a file with syntax errors."""
    (temp_dir / "syntax_error.py").write_text("""
def broken_function(
    # Missing closing parenthesis
    print("This won't parse")
""")

    vulns = analyzer.analyze_file(str(temp_dir / "syntax_error.py"))
    assert len(vulns) == 0  # Should handle gracefully


def test_analyze_empty_file(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test analyzing an empty file."""
    (temp_dir / "empty.py").write_text("")

    vulns = analyzer.analyze_file(str(temp_dir / "empty.py"))
    assert len(vulns) == 0


def test_analyze_file_with_multiple_vulnerabilities(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test file with multiple different vulnerabilities."""
    code = """
import os
import pickle
import hashlib

password = "SuperSecret123!"
api_key = "sk_live_1234567890abcdefghij"

def unsafe_function(user_input, data):
    os.system("ls " + user_input)
    pickle.loads(data)
    hashlib.md5(b"data")
    with open("/data/" + user_input) as f:
        content = f.read()
"""
    (temp_dir / "multiple.py").write_text(code)

    vulns = analyzer.analyze_file(str(temp_dir / "multiple.py"))

    # Should detect multiple vulnerability types
    vuln_types = {v.type for v in vulns}
    assert len(vuln_types) >= 4


def test_confidence_score(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that vulnerabilities have confidence scores."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))
    assert len(vulns) > 0
    assert 0.0 <= vulns[0].confidence <= 1.0


# CWE and OWASP Mapping Tests


def test_cwe_mapping(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that all vulnerabilities have CWE IDs."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
password = "SuperSecret123!"
import pickle
pickle.loads(data)
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))

    for vuln in vulns:
        assert vuln.cwe_id.startswith("CWE-")


def test_owasp_mapping(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that all vulnerabilities have OWASP categories."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
password = "SuperSecret123!"
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))

    for vuln in vulns:
        assert "A" in vuln.owasp_category
        assert "2021" in vuln.owasp_category


# Remediation Tests


def test_remediation_suggestions(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that all vulnerabilities have remediation suggestions."""
    (temp_dir / "vuln.py").write_text("""
import os
os.system("ls " + user_input)
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))

    for vuln in vulns:
        assert len(vuln.remediation) > 0
        assert isinstance(vuln.remediation, str)


def test_code_snippet_extraction(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that code snippets are properly extracted."""
    (temp_dir / "vuln.py").write_text("""
import os

def unsafe_function(user_input):
    os.system("ls " + user_input)
""")

    vulns = analyzer.analyze_file(str(temp_dir / "vuln.py"))
    assert len(vulns) > 0

    # Code snippet should contain the problematic line
    assert "os.system" in vulns[0].code_snippet


# Comprehension scopes and files that can't be analyzed


@pytest.mark.parametrize(
    "code",
    [
        "y = [x for DES in DES.new(k)]",
        "def f():\n    return {DES for DES in DES.new(k)}",
    ],
)
def test_first_iterable_of_comprehension_uses_the_outer_name(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str
) -> None:
    """Test that the first iterable of a comprehension sees the import."""
    path = temp_dir / "first.py"
    path.write_text(f"from Crypto.Cipher import DES\n{code}\n")

    assert len(analyzer.analyze_file(str(path))) == 1


@pytest.mark.parametrize(
    "code",
    [
        "def f(x):\n    [(DES := y) for y in x]\n    DES.new(1)",
        "def f(x):\n    [[(DES := y) for y in z] for z in x]\n    DES.new(1)",
        "def f(x):\n    y = [a for a in x for b in DES.new(a) for DES in b]",
    ],
)
def test_names_bound_in_comprehensions_hide_the_import(
    analyzer: SecurityAnalyzer, temp_dir: Path, code: str
) -> None:
    """Test that a local bound by a comprehension is not taken for the import."""
    path = temp_dir / "local.py"
    path.write_text(f"from Crypto.Cipher import DES\n{code}\n")

    assert analyzer.analyze_file(str(path)) == []


def test_report_lists_files_that_cannot_be_parsed(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that a broken file does not read as a clean one."""
    (temp_dir / "broken.py").write_text("def f(:\n")
    (temp_dir / "fine.py").write_text("x = 1\n")

    report = analyzer.analyze_directory(str(temp_dir))

    assert report.total_files_scanned == 1
    assert len(report.errors) == 1
    assert "broken.py" in report.errors[0]


@pytest.mark.parametrize(
    "content",
    [
        b"\xef\xbb\xbfimport hashlib\nhashlib.md5(b'x')\n",
        b"# -*- coding: latin-1 -*-\nimport hashlib\nhashlib.md5('\xe9'.encode())\n",
    ],
)
def test_file_is_read_in_its_declared_encoding(
    analyzer: SecurityAnalyzer, temp_dir: Path, content: bytes
) -> None:
    """Test files with a byte order mark or a coding declaration."""
    (temp_dir / "encoded.py").write_bytes(content)

    report = analyzer.analyze_directory(str(temp_dir))

    assert report.errors == []
    assert len(report.vulnerabilities) == 1


@pytest.mark.parametrize(
    "header",
    [
        "def g(a=[(DES := y) for y in x]): pass",
        "def g(a=(DES := x)): pass",
        "@[(DES := y) for y in x][0]\ndef g(): pass",
        "class C((DES := x)): pass",
        "g = lambda a=(DES := x): a",
        "[lambda a=(DES := y): a for y in x]",
    ],
)
def test_names_bound_in_the_header_of_a_nested_scope_are_local(
    analyzer: SecurityAnalyzer, temp_dir: Path, header: str
) -> None:
    """Test ``:=`` in what a nested scope evaluates in the function around it."""
    path = temp_dir / "header.py"
    path.write_text(
        "from Crypto.Cipher import DES\ndef f(x):\n    DES.new(1)\n"
        + textwrap.indent(header, "    ")
    )

    assert analyzer.analyze_file(str(path)) == []


def test_report_of_a_single_file(analyzer: SecurityAnalyzer, temp_dir: Path) -> None:
    """Test that a file given in place of a directory is scanned."""
    (temp_dir / "one.py").write_text("import hashlib\nhashlib.md5(b'x')\n")

    report = analyzer.analyze_directory(str(temp_dir / "one.py"))

    assert report.total_files_scanned == 1
    assert len(report.vulnerabilities) == 1


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file permissions"
)
def test_report_lists_directories_that_cannot_be_read(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that an unreadable directory does not read as a clean one."""
    locked = temp_dir / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        report = analyzer.analyze_directory(str(temp_dir))
    finally:
        locked.chmod(0o700)

    assert len(report.errors) == 1
    assert "locked" in report.errors[0]
    assert "locked" in str(report)


def test_snippet_shows_the_flagged_line(
    analyzer: SecurityAnalyzer, temp_dir: Path
) -> None:
    """Test that only newlines count as ends of lines."""
    (temp_dir / "next_line.py").write_bytes(
        b"# coding: latin-1\n# a\x85b\x85c\x85d\nimport hashlib\nhashlib.md5(b'x')\n"
    )

    vulns = analyzer.analyze_file(str(temp_dir / "next_line.py"))

    assert "hashlib.md5" in vulns[0].code_snippet
