"""
Unit tests for BrobotTestScanner.
"""

import tempfile
from pathlib import Path
from typing import Any

from ..core.models import MigrationConfig, TestFile, TestType
from ..discovery.scanner import BrobotTestScanner


class TestBrobotTestScanner:
    """Test cases for BrobotTestScanner."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.scanner = BrobotTestScanner()
        self.temp_dir = None

    def teardown_method(self) -> None:
        """Clean up test fixtures."""
        if self.temp_dir:
            # Cleanup is handled by tempfile context manager
            pass

    def test_scanner_initialization(self) -> None:
        """Test scanner initializes with correct default patterns."""
        assert self.scanner.java_test_patterns == [
            "*Test.java",
            "*Tests.java",
            "Test*.java",
        ]
        assert "*/target/*" in self.scanner.exclude_patterns
        assert "org.junit.Test" in self.scanner.junit_imports

    def test_scan_nonexistent_directory(self) -> None:
        """Test scanning a non-existent directory returns empty list."""
        non_existent = Path("/non/existent/path")
        result = self.scanner.scan_directory(non_existent)
        assert result == []

    def test_scan_empty_directory(self) -> None:
        """Test scanning an empty directory returns empty list."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            result = self.scanner.scan_directory(temp_path)
            assert result == []

    def test_is_test_file_with_junit_import(self) -> None:
        """Test identification of test file with JUnit import."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file = temp_path / "ExampleTest.java"

            test_content = """
package com.example;

import org.junit.Test;
import org.junit.Assert;

public class ExampleTest {
    @Test
    public void testSomething() {
        Assert.assertTrue(true);
    }
}
"""
            test_file.write_text(test_content)

            assert self.scanner._is_test_file(test_file) is True

    def test_is_test_file_with_test_annotation(self) -> None:
        """Test identification of test file with @Test annotation."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file = temp_path / "ExampleTest.java"

            test_content = """
package com.example;

public class ExampleTest {
    @Test
    public void shouldDoSomething() {
        // test code
    }
}
"""
            test_file.write_text(test_content)

            assert self.scanner._is_test_file(test_file) is True

    def test_is_test_file_with_test_method_pattern(self) -> None:
        """Test identification of test file with test method pattern."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file = temp_path / "ExampleTest.java"

            test_content = """
package com.example;

public class ExampleTest {
    public void testSomething() {
        // test code
    }
}
"""
            test_file.write_text(test_content)

            assert self.scanner._is_test_file(test_file) is True

    def test_is_not_test_file(self) -> None:
        """Test identification of non-test file."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            regular_file = temp_path / "RegularClass.java"

            regular_content = """
package com.example;

public class RegularClass {
    public void doSomething() {
        // regular code
    }
}
"""
            regular_file.write_text(regular_content)

            assert self.scanner._is_test_file(regular_file) is False

    def test_extract_package(self) -> None:
        """Test package extraction from Java file."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file = temp_path / "ExampleTest.java"

            test_content = """
package com.example.test;

import org.junit.Test;

public class ExampleTest {
    @Test
    public void testSomething() {
        // test code
    }
}
"""
            test_file.write_text(test_content)

            package = self.scanner._extract_package(test_file)
            assert package == "com.example.test"

    def test_extract_package_no_package(self) -> None:
        """Test package extraction when no package declaration exists."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file = temp_path / "ExampleTest.java"

            test_content = """
import org.junit.Test;

public class ExampleTest {
    @Test
    public void testSomething() {
        // test code
    }
}
"""
            test_file.write_text(test_content)

            package = self.scanner._extract_package(test_file)
            assert package == ""

    def test_classify_unit_test(self) -> None:
        """Test classification of unit test."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file_path = temp_path / "UserServiceTest.java"

            test_content = """
package com.example.service;

import org.junit.Test;
import org.mockito.Mock;

public class UserServiceTest {
    @Mock
    private UserRepository userRepository;

    @Test
    public void testFindUser() {
        // unit test code
    }
}
"""
            test_file_path.write_text(test_content)

            test_file = self.scanner._create_test_file(test_file_path)
            assert test_file is not None
            test_type = self.scanner.classify_test_type(test_file)

            assert test_type == TestType.UNIT

    def test_classify_integration_test_by_path(self) -> None:
        """Test classification of integration test by path."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            integration_dir = temp_path / "integration"
            integration_dir.mkdir()
            test_file_path = integration_dir / "UserServiceIntegrationTest.java"

            test_content = """
package com.example.integration;

import org.junit.Test;

public class UserServiceIntegrationTest {
    @Test
    public void testUserWorkflow() {
        // integration test code
    }
}
"""
            test_file_path.write_text(test_content)

            test_file = self.scanner._create_test_file(test_file_path)
            assert test_file is not None
            test_type = self.scanner.classify_test_type(test_file)

            assert test_type == TestType.INTEGRATION

    def test_classify_integration_test_by_spring_annotation(self) -> None:
        """Test classification of integration test by Spring Boot annotation."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file_path = temp_path / "UserControllerTest.java"

            test_content = """
package com.example.controller;

import org.junit.Test;
import org.springframework.boot.test.context.SpringBootTest;

@SpringBootTest
public class UserControllerTest {
    @Test
    public void testCreateUser() {
        // integration test code
    }
}
"""
            test_file_path.write_text(test_content)

            test_file = self.scanner._create_test_file(test_file_path)
            assert test_file is not None
            test_type = self.scanner.classify_test_type(test_file)

            assert test_type == TestType.INTEGRATION

    def test_extract_dependencies(self) -> None:
        """Test dependency extraction from test file."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file_path = temp_path / "ExampleTest.java"

            test_content = """
package com.example;

import org.junit.Test;
import org.junit.Assert;
import org.mockito.Mock;
import java.util.List;
import com.example.service.UserService;

public class ExampleTest {
    @Test
    public void testSomething() {
        Assert.assertTrue(true);
    }
}
"""
            test_file_path.write_text(test_content)

            test_file = self.scanner._create_test_file(test_file_path)
            assert test_file is not None
            dependencies = self.scanner.extract_dependencies(test_file)

            # Check that dependencies were extracted
            assert len(dependencies) > 0

            # Check specific dependencies
            import_names = [dep.java_import for dep in dependencies]
            assert "org.junit.Test" in import_names
            assert "org.junit.Assert" in import_names
            assert "org.mockito.Mock" in import_names
            assert "java.util.List" in import_names
            assert "com.example.service.UserService" in import_names

    def test_map_to_python_equivalent(self) -> None:
        """Test mapping of Java imports to Python equivalents."""
        assert self.scanner._map_to_python_equivalent("org.junit.Test") == "pytest"
        assert (
            self.scanner._map_to_python_equivalent("org.mockito.Mock")
            == "unittest.mock.Mock"
        )
        assert self.scanner._map_to_python_equivalent("java.util.List") == "typing.List"
        assert (
            self.scanner._map_to_python_equivalent("unknown.import") == "unknown.import"
        )

    def test_requires_adaptation(self) -> None:
        """Test identification of imports requiring adaptation."""
        assert self.scanner._requires_adaptation("org.junit.Test") is True
        assert self.scanner._requires_adaptation("org.mockito.Mock") is True
        assert self.scanner._requires_adaptation("java.util.List") is False
        assert self.scanner._requires_adaptation("com.example.CustomClass") is False

    def test_is_excluded(self) -> None:
        """Test exclusion pattern matching."""
        target_path = Path("/project/target/classes/Test.java")
        build_path = Path("/project/build/Test.java")
        git_path = Path("/project/.git/Test.java")
        regular_path = Path("/project/src/Test.java")

        assert self.scanner._is_excluded(target_path) is True
        assert self.scanner._is_excluded(build_path) is True
        assert self.scanner._is_excluded(git_path) is True
        assert self.scanner._is_excluded(regular_path) is False

    def test_scan_directory_with_test_files(self) -> None:
        """Test scanning directory with actual test files."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)

            # Create test directory structure
            src_dir = temp_path / "src" / "test" / "java" / "com" / "example"
            src_dir.mkdir(parents=True)

            # Create a valid test file
            test_file = src_dir / "UserServiceTest.java"
            test_content = """
package com.example;

import org.junit.Test;
import org.junit.Assert;

public class UserServiceTest {
    @Test
    public void testFindUser() {
        Assert.assertTrue(true);
    }
}
"""
            test_file.write_text(test_content)

            # Create a non-test file (should be ignored)
            non_test_file = src_dir / "UserService.java"
            non_test_content = """
package com.example;

public class UserService {
    public void findUser() {
        // regular code
    }
}
"""
            non_test_file.write_text(non_test_content)

            # Scan the directory
            result = self.scanner.scan_directory(temp_path)

            # Should find only the test file
            assert len(result) == 1
            assert result[0].class_name == "UserServiceTest"
            assert result[0].package == "com.example"
            assert result[0].test_type == TestType.UNIT

    def test_create_test_file_success(self) -> None:
        """Test successful creation of TestFile object."""
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            test_file_path = temp_path / "ExampleTest.java"

            test_content = """
package com.example;

import org.junit.Test;

public class ExampleTest {
    @Test
    public void testSomething() {
        // test code
    }
}
"""
            test_file_path.write_text(test_content)

            test_file = self.scanner._create_test_file(test_file_path)

            assert test_file is not None
            assert test_file.class_name == "ExampleTest"
            assert test_file.package == "com.example"
            assert test_file.path == test_file_path
            assert len(test_file.dependencies) > 0

    def test_classify_unit_directory(self) -> None:
        """Test that the "it" in "unit" does not mark an integration test."""
        test_file = TestFile(
            path=Path("/project/unit/UserServiceTest.java"),
            test_type=TestType.UNKNOWN,
            class_name="UserServiceTest",
        )

        assert self.scanner.classify_test_type(test_file) == TestType.UNIT

    def test_create_test_file_with_invalid_file(self) -> None:
        """Test TestFile creation with invalid file."""
        non_existent = Path("/non/existent/file.java")

        # Should handle gracefully and return None
        test_file = self.scanner._create_test_file(non_existent)
        assert test_file is None

    def test_scanned_file_keeps_its_java_code(self, tmp_path: Path) -> None:
        """Test that the translators get the code, and each file once."""
        java_code = (
            "import org.junit.Test;\n\n"
            "public class TestUserTest {\n    @Test public void testIt() {}\n}\n"
        )
        (tmp_path / "TestUserTest.java").write_text(java_code)
        self.scanner.java_test_patterns = ["*Test.java", "Test*.java"]

        test_files = self.scanner.scan_directory(tmp_path)

        assert [file.original_content for file in test_files] == [java_code]

    def test_directories_above_the_source_do_not_classify(self, tmp_path: Path) -> None:
        """Test that only the directories below the scanned one name a test level."""
        source = tmp_path / "system" / "src"
        for name in ("unit/UserTest.java", "integration/UserTest.java"):
            (source / name).parent.mkdir(parents=True)
            (source / name).write_text("import org.junit.Test;\n")

        test_types = {
            file.path.parent.name: file.test_type
            for file in self.scanner.scan_directory(source)
        }

        assert test_types == {
            "unit": TestType.UNIT,
            "integration": TestType.INTEGRATION,
        }

    def test_configured_patterns_are_used(self, tmp_path: Path) -> None:
        """Test that the configuration decides which files are read."""
        for name in ("a/UserTest.java", "b/UserTest.java", "b/TestOrder.java"):
            (tmp_path / name).parent.mkdir(exist_ok=True)
            (tmp_path / name).write_text("import org.junit.Test;")

        def scan(**patterns: Any) -> list[str]:
            config = MigrationConfig([tmp_path], tmp_path, **patterns)
            files = BrobotTestScanner(config).scan_directory(tmp_path)
            return [str(f.path.relative_to(tmp_path)) for f in files]

        assert scan() == ["a/UserTest.java", "b/TestOrder.java", "b/UserTest.java"]
        assert scan(java_test_patterns=["Test*.java"]) == ["b/TestOrder.java"]
        assert scan(exclude_patterns=["*/a/*"]) == ["b/TestOrder.java", "b/UserTest.java"]
        assert scan(exclude_patterns=["**/b/**"]) == ["a/UserTest.java"]

    def test_configuration_class_is_not_a_test(self, tmp_path: Path) -> None:
        """Test that @TestConfiguration is not read as @Test."""
        (tmp_path / "TestBeans.java").write_text("@TestConfiguration class TestBeans {}")

        assert self.scanner.scan_directory(tmp_path) == []
