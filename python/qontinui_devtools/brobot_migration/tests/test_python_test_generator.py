"""
from typing import Any

Unit tests for PythonTestGenerator.
"""

import re
from pathlib import Path

from qontinui_devtools.brobot_migration.core.models import (
    Dependency,
    MockUsage,
    TestFile,
    TestMethod,
    TestType,
)
from qontinui_devtools.brobot_migration.core.python_names import (
    python_class_name,
    python_test_name,
)
from qontinui_devtools.brobot_migration.execution.python_test_generator import PythonTestGenerator


class TestPythonTestGenerator:
    """Test cases for PythonTestGenerator."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.generator = PythonTestGenerator()

    def test_initialization(self) -> None:
        """Test that generator initializes correctly."""
        assert self.generator is not None
        assert len(self.generator.dependency_mappings) > 0
        assert len(self.generator.pytest_fixtures) > 0

    def test_dependency_mappings_include_junit(self) -> None:
        """Test that JUnit dependencies are mapped correctly."""
        mappings = self.generator.dependency_mappings
        assert "org.junit.jupiter.api.Test" in mappings
        assert mappings["org.junit.jupiter.api.Test"] == "pytest"
        assert "org.junit.jupiter.api.Assertions" in mappings

    def test_dependency_mappings_include_mockito(self) -> None:
        """Test that Mockito dependencies are mapped correctly."""
        mappings = self.generator.dependency_mappings
        assert "org.mockito.Mock" in mappings
        assert mappings["org.mockito.Mock"] == "unittest.mock"

    def test_convert_class_name(self) -> None:
        """Test Java class name conversion to Python."""
        # Test class with Test suffix
        result = python_class_name("UserServiceTest")
        assert result == "TestUserService"

        # Test class without Test suffix
        result = python_class_name("UserService")
        assert result == "TestUserService"

        # Test class already starting with Test
        result = python_class_name("TestUserService")
        assert result == "TestTestUserService"

    def test_convert_method_name(self) -> None:
        """Test Java method name conversion to Python."""
        # Test method without test prefix
        result = python_test_name("shouldCreateUser")
        assert result == "test_shouldCreateUser"

        # Test method with test prefix
        result = python_test_name("testCreateUser")
        assert result == "test_create_user"

        # Test method with Test in name
        result = python_test_name("createUserTest")
        assert result == "test_createUser_test"

    def test_translate_assertions_basic(self) -> None:
        """Test basic JUnit assertion translation."""
        # assertEquals
        result = self.generator.translate_assertions("assertEquals(expected, actual)")
        assert result == "assert actual == expected"

        # assertTrue
        result = self.generator.translate_assertions("assertTrue(condition)")
        assert result == "assert condition"

        # assertFalse
        result = self.generator.translate_assertions("assertFalse(condition)")
        assert result == "assert not condition"

        # assertNull
        result = self.generator.translate_assertions("assertNull(value)")
        assert result == "assert value is None"

        # assertNotNull
        result = self.generator.translate_assertions("assertNotNull(value)")
        assert result == "assert value is not None"

    def test_generate_imports_basic(self) -> None:
        """Test basic import generation."""
        test_file = TestFile(
            path=Path("test.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            dependencies=[],
            mock_usage=[],
        )

        imports = self.generator._generate_imports(test_file)

        # Should always include pytest
        assert "import pytest" in imports
        # qontinui has no core module, so importing it breaks collection
        assert not any("qontinui.core" in imp for imp in imports)

    def test_generate_imports_with_mocks(self) -> None:
        """Test import generation with mock usage."""
        mock_usage = MockUsage(mock_type="spring_mock", mock_class="UserRepository")

        test_file = TestFile(
            path=Path("test.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            dependencies=[],
            mock_usage=[mock_usage],
        )

        imports = self.generator._generate_imports(test_file)

        # Should include mock imports
        assert any("unittest.mock" in imp for imp in imports)
        assert any("QontinuiMockGenerator" in imp for imp in imports)

    def test_generate_imports_integration_test(self) -> None:
        """Test import generation for integration tests."""
        test_file = TestFile(
            path=Path("test.java"),
            test_type=TestType.INTEGRATION,
            class_name="UserServiceIntegrationTest",
            dependencies=[],
            mock_usage=[],
        )

        imports = self.generator._generate_imports(test_file)

        # Should include integration test imports
        assert any("ConfigurationManager" in imp for imp in imports)
        assert not any("qontinui.startup" in imp for imp in imports)

    def test_generate_test_method_basic(self) -> None:
        """Test basic test method generation."""
        test_method = TestMethod(
            name="shouldCreateUser",
            body='User user = new User();\nassertEquals("test", user.getName());',
        )

        result = self.generator._generate_test_method(test_method)

        # Should have proper method signature
        assert "def test_shouldCreateUser(self):" in result
        # Should have docstring
        assert '    """Migrated from shouldCreateUser."""' in result
        # Should convert assertions
        assert any("assert" in line for line in result)

    def test_generate_test_method_with_mocks(self) -> None:
        """Test test method generation with mocks."""
        mock_usage = MockUsage(mock_type="spring_mock", mock_class="UserRepository")

        test_method = TestMethod(
            name="shouldCreateUser", body="// test body", mock_usage=[mock_usage]
        )

        result = self.generator._generate_test_method(test_method)

        # Should include mock setup
        assert any("mock_" in line for line in result)

    def test_generate_setup_method(self) -> None:
        """Test setup method generation."""
        setup_method = TestMethod(name="setUp", body="// setup code")

        result = self.generator._generate_setup_method(setup_method)

        # Should convert to pytest fixture
        assert "def setup_method(self):" in result
        assert '    """Migrated from setUp."""' in result

    def test_generate_setup_method_class_level(self) -> None:
        """Test class-level setup method generation."""
        setup_method = TestMethod(name="setUpClass", body="// class setup code")

        result = self.generator._generate_setup_method(setup_method)

        # Should be class method
        assert "@classmethod" in result
        assert "def setup_class(cls):" in result

    def test_translate_test_file_complete(self) -> None:
        """Test complete test file translation."""
        test_method = TestMethod(
            name="shouldCreateUser", body='assertEquals("expected", actual);'
        )

        test_file = TestFile(
            path=Path("UserServiceTest.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            package="com.example.service",
            dependencies=[Dependency(java_import="org.junit.jupiter.api.Test")],
            test_methods=[test_method],
        )

        result = self.generator.translate_test_file(test_file)

        # Should have file header
        assert "Migrated test file from Java" in result
        assert "UserServiceTest.java" in result

        # Should have imports
        assert "import pytest" in result

        # Should have class definition
        assert "class TestUserService:" in result

        # Should have test method
        assert "def test_shouldCreateUser(self):" in result

        # Should have converted assertions
        assert "assert" in result

    def test_generate_test_file_path(self) -> None:
        """Test test file path generation."""
        test_file = TestFile(
            path=Path("UserServiceTest.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            package="com.example.service",
        )

        target_dir = Path("/target/tests")
        result = self.generator.generate_test_file_path(test_file, target_dir)

        expected = Path("/target/tests/com/example/service/test_userservice.py")
        assert result == expected

    def test_generate_test_file_path_no_package(self) -> None:
        """Test test file path generation without package."""
        test_file = TestFile(
            path=Path("UserServiceTest.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            package="",
        )

        target_dir = Path("/target/tests")
        result = self.generator.generate_test_file_path(test_file, target_dir)

        expected = Path("/target/tests/test_userservice.py")
        assert result == expected

    def test_validate_generated_file_valid(self) -> None:
        """Test validation of valid generated file."""
        valid_content = '''
import pytest

class TestUserService:
    """Test class."""

    def test_create_user(self) -> None:
        """Test method."""
        assert True
'''

        errors = self.generator.validate_generated_file(valid_content)
        assert len(errors) == 0

    def test_validate_generated_file_syntax_error(self) -> None:
        """Test validation catches syntax errors."""
        invalid_content = """
import pytest

class TestUserService
    def test_create_user(self) -> None:
        assert True
"""

        errors = self.generator.validate_generated_file(invalid_content)
        assert len(errors) > 0
        assert any("Syntax error" in error for error in errors)

    def test_validate_generated_file_missing_pytest(self) -> None:
        """Test validation catches missing pytest import."""
        content_without_pytest = """
class TestUserService:
    def test_create_user(self) -> None:
        assert True
"""

        errors = self.generator.validate_generated_file(content_without_pytest)
        assert any("Missing pytest import" in error for error in errors)

    def test_validate_generated_file_no_test_methods(self) -> None:
        """Test validation catches missing test methods."""
        content_without_tests = """
import pytest

class TestUserService:
    def setup_method(self) -> None:
        pass
"""

        errors = self.generator.validate_generated_file(content_without_tests)
        assert any("No test methods found" in error for error in errors)

    def test_validate_generated_file_no_test_class(self) -> None:
        """Test validation catches missing test class."""
        content_without_class = """
import pytest

def test_something() -> None:
    assert True
"""

        errors = self.generator.validate_generated_file(content_without_class)
        assert any("No test class found" in error for error in errors)

    def test_convert_method_body_basic(self) -> None:
        """Test basic method body conversion."""
        java_body = """String name = "test";
int count = 5;
assertEquals(expected, actual);"""

        result = self.generator._convert_method_body(java_body)

        # Should drop the types
        assert 'name = "test"' in result
        assert "count = 5" in result

        # Should convert assertions
        assert any("assert actual == expected" in line for line in result)

    def test_convert_method_body_literals(self) -> None:
        """Test that Java literals are converted, but not inside strings."""
        result = self.generator._convert_method_body(
            'assertTrue(true);\nservice.load("true or null", null);'
        )

        assert result == ["assert True", 'service.load("true or null", None)']

    def test_convert_method_body_comment_after_code(self) -> None:
        """Test that the code before a comment is converted as without it."""
        assert self.generator._convert_method_body(
            'store.open("http://x"); // the store\n// alone\n'
            "assertEquals(42L, total); // not 41L\n"
            "assertThrows(IOException.class, () -> store.read()); // closed\n"
        ) == [
            'store.open("http://x")  # the store',
            "assert total == 42  # not 41L",
            "with pytest.raises(IOException):  # closed",
            "    store.read()",
        ]
        # A line of a text block is no comment
        assert self.generator._convert_method_body('f("""\nhttp://x\n""");')[1] == (
            "http://x"
        )

    def test_convert_method_body_numbers_and_classes(self) -> None:
        """Test literals that would make the whole file a syntax error."""
        result = self.generator._convert_method_body(
            "assertEquals(42L, total);\nassertEquals(User.class, store.type());"
        )

        assert result == ["assert total == 42", "assert store.type() == User"]

    def test_convert_method_body_empty(self) -> None:
        """Test empty method body conversion."""
        result = self.generator._convert_method_body("")
        assert result == ["pass"]

    def test_get_python_equivalent_with_mapping(self) -> None:
        """Test getting Python equivalent for mapped dependency."""
        dependency = Dependency(java_import="org.junit.jupiter.api.Test")
        result = self.generator._get_python_equivalent(dependency)
        assert result == "pytest"

    def test_get_python_equivalent_with_explicit(self) -> None:
        """Test getting Python equivalent with explicit mapping."""
        dependency = Dependency(
            java_import="com.example.Custom", python_equivalent="custom_module"
        )
        result = self.generator._get_python_equivalent(dependency)
        assert result == "custom_module"

    def test_get_python_equivalent_unknown(self) -> None:
        """Test getting Python equivalent for unknown dependency."""
        dependency = Dependency(java_import="com.unknown.Library")
        result = self.generator._get_python_equivalent(dependency)
        assert result is None

    def test_translate_assertions_splits_at_the_argument_comma(self) -> None:
        """Test arguments that contain a comma or a parenthesis."""
        for java, python in [
            ('assertEquals("a, b", x)', 'assert x == "a, b"'),
            ("assertEquals(add(1, 2), 3)", "assert 3 == add(1, 2)"),
            ("assertNull(f(1))", "assert f(1) is None"),
        ]:
            assert self.generator.translate_assertions(java) == python

    def test_convert_method_body_keeps_blocks_together(self) -> None:
        """Test that each line of a conversion is a line of the body."""
        result = self.generator._convert_method_body(
            "assertThrows(IOException.class, () -> load(null));"
        )

        assert result == ["with pytest.raises(IOException):", "    load(None)"]

    def test_methods_do_not_replace_each_other(self) -> None:
        """Test that each Java method stays a Python method."""
        code = self.generator.generate_python_test_file(
            TestFile(
                path=Path("FooTest.java"),
                test_type=TestType.UNIT,
                class_name="FooTest",
                test_methods=[
                    TestMethod(name="testFoo", body="a();"),
                    TestMethod(name="foo", body="b();"),
                    TestMethod(name="foo_2", body="c();"),
                ],
            )
        )

        names = re.findall(r"def (test_\w+)", code)
        assert names == ["test_foo", "test_foo_3", "test_foo_2"]

    def test_missing_body_is_skipped(self) -> None:
        """Test that a test without a known body does not pass."""
        lines = self.generator._generate_test_method(TestMethod(name="testFoo"))

        assert lines[-1].startswith("    pytest.skip(")
