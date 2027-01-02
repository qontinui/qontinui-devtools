"""
Unit tests for JavaToPythonTranslator.
"""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from qontinui_devtools.brobot_migration.core.models import (
    Dependency,
    MockUsage,
    TestFile,
    TestMethod,
    TestType,
)
from qontinui_devtools.brobot_migration.execution.pytest_runner import PytestRunner
from qontinui_devtools.brobot_migration.translation.java_to_python_translator import (
    JavaToPythonTranslator,
)


class TestJavaToPythonTranslator:
    """Test cases for JavaToPythonTranslator."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.translator = JavaToPythonTranslator()

    def test_camel_to_snake_conversion(self) -> None:
        """Test camelCase to snake_case conversion."""
        assert self.translator._camel_to_snake("testMethod") == "test_method"
        assert self.translator._camel_to_snake("getUserName") == "get_user_name"
        assert self.translator._camel_to_snake("XMLParser") == "xml_parser"
        assert self.translator._camel_to_snake("simpleTest") == "simple_test"
        assert self.translator._camel_to_snake("test") == "test"

    def test_java_type_translation(self) -> None:
        """Test Java type to Python type translation."""
        type_mappings = self.translator._java_to_python_types

        assert type_mappings["String"] == "str"
        assert type_mappings["Integer"] == "int"
        assert type_mappings["Boolean"] == "bool"
        assert type_mappings["List"] == "List"
        assert type_mappings["Map"] == "Dict"
        assert type_mappings["void"] == "None"

    def test_method_signature_translation(self) -> None:
        """Test Java method signature translation."""
        java_signature = "public void testSomething(String param1, Integer param2)"
        python_signature = self.translator._translate_method_signature(java_signature)

        expected = "def test_something(self, param1: str, param2: int):"
        assert python_signature == expected

    def test_parameter_translation(self) -> None:
        """Test Java parameter translation."""
        # Simple parameter
        result = self.translator._translate_parameter("String userName")
        assert result == "user_name: str"

        # Parameter with annotation
        result = self.translator._translate_parameter("@Mock UserService userService")
        assert result == "user_service: UserService"

    def test_variable_declaration_translation(self) -> None:
        """Test Java variable declaration translation."""
        java_line = 'String userName = "test"'
        python_line = self.translator._translate_variable_declarations(java_line)

        assert python_line == 'user_name = "test"'

    def test_boolean_value_translation(self) -> None:
        """Test Java boolean value translation."""
        assert self.translator._translate_value("true") == "True"
        assert self.translator._translate_value("false") == "False"
        assert self.translator._translate_value("null") == "None"

    def test_constructor_call_translation(self) -> None:
        """Test Java constructor call translation."""
        # ArrayList
        result = self.translator._translate_constructor_call("new ArrayList()")
        assert result == "list()"

        # HashMap
        result = self.translator._translate_constructor_call("new HashMap()")
        assert result == "dict()"

        # Custom class
        result = self.translator._translate_constructor_call("new UserService(param)")
        assert result == "UserService(param)"

    def test_method_call_translation(self) -> None:
        """Test Java method call translation."""
        java_line = "userService.getUserName()"
        python_line = self.translator._translate_method_calls(java_line)

        assert python_line == "user_service.get_user_name()"

    def test_assertion_translation(self) -> None:
        """Test that a converted assertion checks what the JUnit one checks."""
        for java, python in [
            ("assertTrue(isValid);", "assert is_valid"),
            ("assertFalse(isValid);", "assert not is_valid"),
            ("assertEquals(5, calc.addAll(2, 3));", "assert calc.add_all(2, 3) == 5"),
            ("assertNull(x);", "assert x is None"),
            ("assertNotNull(x);", "assert x is not None"),
        ]:
            assert self.translator._translate_java_line(java) == python

    def test_block_of_a_converted_assertion_stays_indented(self) -> None:
        """Test that the code inside pytest.raises is not moved out of it."""
        lines = self.translator._translate_test_method_full(
            TestMethod(
                name="testLoad",
                body="assertThrows(IOException.class, () -> store.loadAll());",
            )
        )

        assert lines == [
            "def test_load(self):",
            "    with pytest.raises(IOException):",
            "        store.load_all()",
        ]

    def test_java_line_translation(self) -> None:
        """Test complete Java line translation."""
        # Variable declaration with method call
        java_line = "String result = userService.getUserName();"
        python_line = self.translator._translate_java_line(java_line)

        expected = "result = user_service.get_user_name()"
        assert python_line == expected

    def test_method_body_translation(self) -> None:
        """Test Java method body translation."""
        java_body = """
        String userName = "test";
        Boolean isValid = userService.validateUser(userName);
        assertTrue(isValid);
        """

        python_lines = self.translator._translate_method_body(java_body)

        expected_lines = [
            'user_name = "test"',
            "is_valid = user_service.validate_user(user_name)",
            "assert is_valid",
        ]

        assert python_lines == expected_lines

    def test_setup_method_translation(self) -> None:
        """Test @Before method translation."""
        setup_method = TestMethod(
            name="setUp",
            annotations=["@Before"],
            body="userService = new UserService();",
        )

        python_lines = self.translator._translate_setup_method(setup_method)

        assert "@pytest.fixture(autouse=True)" in python_lines
        assert "def set_up(self):" in python_lines
        assert "    user_service = UserService()" in python_lines

    def test_teardown_method_translation(self) -> None:
        """Test @After method translation."""
        teardown_method = TestMethod(
            name="tearDown", annotations=["@After"], body="userService.cleanup();"
        )

        python_lines = self.translator._translate_teardown_method(teardown_method)

        assert "@pytest.fixture(autouse=True)" in python_lines
        assert "def tear_down(self):" in python_lines
        assert "    yield" in python_lines
        assert "    user_service.cleanup()" in python_lines

    def test_test_method_translation(self) -> None:
        """Test @Test method translation."""
        test_method = TestMethod(
            name="testUserValidation",
            annotations=["@Test"],
            body='String userName = "test";\nBoolean result = userService.validateUser(userName);\nassertTrue(result);',
        )

        python_lines = self.translator._translate_test_method_full(test_method)

        assert "def test_user_validation(self):" in python_lines
        assert '    user_name = "test"' in python_lines
        assert "    result = user_service.validate_user(user_name)" in python_lines
        assert "    assert result" in python_lines

    def test_test_method_with_timeout(self) -> None:
        """Test @Test method with timeout annotation."""
        test_method = TestMethod(
            name="testWithTimeout",
            annotations=["@Test(timeout = 5000)"],
            body="// test code",
        )

        python_lines = self.translator._translate_test_method_full(test_method)

        assert "@pytest.mark.timeout(5.0)" in python_lines
        assert "def test_with_timeout(self):" in python_lines

    def test_test_method_with_expected_exception(self) -> None:
        """Test @Test method that passes only if its body raises."""
        test_method = TestMethod(
            name="testInvalidUser",
            annotations=["@Test(expected = ValueError.class)"],
            body='userService.load("invalidUser", null);',
        )

        python_lines = self.translator._translate_test_method_full(test_method)

        assert python_lines == [
            "def test_invalid_user(self):",
            "    with pytest.raises(ValueError):",
            '        user_service.load("invalidUser", None)',
        ]

    def _run_expecting_exception(self, java_body: str, **names: object) -> None:
        """Run the migrated form of a test that expects an Exception."""
        lines = self.translator._translate_test_method_full(
            TestMethod(
                name="testRun",
                annotations=["@Test(expected = Exception.class)"],
                body=java_body,
            )
        )
        namespace: dict[str, Any] = {"pytest": pytest, **names}
        exec("\n".join(lines), namespace)
        namespace["test_run"](None)

    @pytest.mark.parametrize(
        "assertion",
        [
            "Mockito.verify(m).bar();",
            "if (x) Assert.fail();",
            "checkUser(user);",
            "fail(a, b);",
            "assertEquals(x, 1, y, z);",
            "assertEquals(1, 2);",
            "helper.check(1);",
        ],
    )
    def test_expected_exception_is_not_the_error_of_an_assertion(
        self, assertion: str
    ) -> None:
        """Test that the migrated test fails if the code under test throws nothing."""
        helper = Mock()
        helper.check.side_effect = AssertionError

        with pytest.raises((AssertionError, SyntaxError)):
            self._run_expecting_exception(
                f"service.run();\n{assertion}", service=Mock(), helper=helper
            )

    def test_expected_exception_of_the_code_under_test(self) -> None:
        """Test that only an error of the code under test is the expected one."""
        service = Mock()
        service.run.side_effect = ValueError

        self._run_expecting_exception("service.run();", service=service)
        with pytest.raises(AssertionError):
            self._run_expecting_exception("service.run();")
        with pytest.raises(pytest.skip.Exception):
            self._run_expecting_exception("list.get(5);")
        with pytest.raises(pytest.skip.Exception):
            self._run_expecting_exception("service.run(List.of(1));", service=Mock())
        self._run_expecting_exception("// list.get(5)\nservice.run();", service=service)

    def test_expected_exception_after_an_expected_exception(self) -> None:
        """Test that the error of the first block is not taken for the second."""
        service = Mock()
        service.run.side_effect = ValueError
        first = "assertThrows(Exception.class, () -> service.run());\n"

        self._run_expecting_exception(first + "service.run();", service=service)
        for second in ("assertEquals(1, 2);", "checkUser(1);"):
            with pytest.raises(AssertionError):
                self._run_expecting_exception(first + second, service=service)
        with pytest.raises(pytest.skip.Exception):
            self._run_expecting_exception(
                first + "raised.run();", service=service, raised=Mock()
            )

    def test_numbers_and_classes_in_a_body(self) -> None:
        """Test literals that would make the whole file a syntax error."""
        assert self.translator._translate_method_body(
            "long total = 42L;\nassertEquals(42L, total);\n"
            "assertEquals(User.class, userStore.type());"
        ) == ["total = 42", "assert total == 42", "assert user_store.type() == User"]

    def test_comment_after_code(self) -> None:
        """Test that the code before a comment is translated as without it."""
        assert self.translator._translate_method_body(
            'userStore.open("http://x"); // the userStore\n'
            "assertEquals(42L, total); // not 41L\n"
            "assertThrows(IOException.class, () -> store.read()); // closed\n"
        ) == [
            'user_store.open("http://x")  # the userStore',
            "assert total == 42  # not 41L",
            "with pytest.raises(IOException):  # closed",
            "    store.read()",
        ]

    def test_comment_only_body_is_valid_python(self) -> None:
        """Test that a body of comments still makes a block."""
        assert self.translator._translate_method_body("// test code") == [
            "# test code",
            "pass",
        ]

    def test_python_imports_generation(self) -> None:
        """Test Python import generation from Java dependencies."""
        test_file = TestFile(
            path=Path("TestClass.java"),
            test_type=TestType.UNIT,
            class_name="TestClass",
            dependencies=[
                Dependency(java_import="java.util.List"),
                Dependency(java_import="org.junit.Test"),
                Dependency(java_import="org.mockito.Mock"),
            ],
            mock_usage=[MockUsage(mock_type="spring_mock", mock_class="UserService")],
        )

        imports = self.translator._generate_python_imports(test_file)

        assert "import pytest" in imports
        assert "from typing import Any, Dict, List, Optional" in imports
        assert "from typing import List" in imports
        assert "from unittest.mock import Mock, patch, MagicMock" in imports

    def test_class_definition_translation(self) -> None:
        """Test Java class definition translation."""
        result = self.translator._translate_class_definition("UserServiceTest")
        assert result == "class TestUserService:"

        result = self.translator._translate_class_definition("SimpleTest")
        assert result == "class TestSimple:"

    def test_complete_test_file_translation(self) -> None:
        """Test complete test file translation."""
        test_file = TestFile(
            path=Path("UserServiceTest.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            dependencies=[
                Dependency(java_import="org.junit.Test"),
                Dependency(java_import="org.junit.Before"),
            ],
            setup_methods=[
                TestMethod(
                    name="setUp",
                    annotations=["@Before"],
                    body="userService = new UserService();",
                )
            ],
            test_methods=[
                TestMethod(
                    name="testValidUser",
                    annotations=["@Test"],
                    body='String user = "valid";\nBoolean result = userService.validate(user);\nassertTrue(result);',
                )
            ],
        )

        python_code = self.translator.translate_test_file(test_file)

        # Check that the generated code contains expected elements
        assert "import pytest" in python_code
        assert "class TestUserService:" in python_code
        assert "@pytest.fixture(autouse=True)" in python_code
        assert "def set_up(self):" in python_code
        assert "def test_valid_user(self):" in python_code
        assert "user_service = UserService()" in python_code
        assert "assert result" in python_code

    def test_extract_method_signature(self) -> None:
        """Test method signature extraction from Java code."""
        java_method = """
        @Test
        public void testSomething(String param) {
            // method body
        }
        """

        signature = self.translator._extract_method_signature(java_method)
        assert (
            signature is not None
            and "public void testSomething(String param)" in signature
        )

    def test_extract_method_body(self) -> None:
        """Test method body extraction from Java code."""
        java_method = """
        public void testMethod() {
            String test = "value";
            assertTrue(test != null);
        }
        """

        body = self.translator._extract_method_body(java_method)
        expected_lines = ['String test = "value"', "assertTrue(test != null)"]

        for expected_line in expected_lines:
            assert expected_line.strip() in body

    def test_constructor_inside_another_expression_is_kept(self) -> None:
        """Test that only a value that is a constructor call is rewritten."""
        for value in [
            'service.save(new User("a"))',
            "cond ? new A(1) : new B(2)",
            "new Outer(new Inner())",
        ]:
            assert self.translator._translate_value(value) == value

    def test_collection_constructors_keep_their_argument(self) -> None:
        """Test that a copied collection is not emptied or nested."""
        assert self.translator._translate_value("new ArrayList(other)") == "list(other)"
        assert self.translator._translate_value("new HashMap(other)") == "dict(other)"
        assert self.translator._translate_value("new HashSet(other)") == "set(other)"

    def _first_lines(self, annotation: str) -> list[str]:
        return self.translator._translate_test_method_full(
            TestMethod(name="testRun", annotations=[annotation], body="run();")
        )[:2]

    def test_timeout_literals(self) -> None:
        """Test that the limit is the whole Java number, or visibly missing."""
        for timeout in ("5_000", "5000L", "5000"):
            assert self._first_lines(f"@Test(timeout = {timeout})") == [
                "@pytest.mark.timeout(5.0)",
                "def test_run(self):",
            ]
        assert self._first_lines("@Test(timeout = 5 * 1000)") == [
            "# Not translated: @Test(timeout = 5 * 1000)",
            "def test_run(self):",
        ]

    def test_qualified_expected_exception(self) -> None:
        """Test that the package is dropped and the exception is not."""
        assert self._first_lines("@Test(expected = java.io.IOException.class)") == [
            "def test_run(self):",
            "    with pytest.raises(IOException):",
        ]

    def test_methods_do_not_replace_each_other(self) -> None:
        """Test that each Java method stays a Python method."""
        code = self.translator.translate_test_file(
            TestFile(
                path=Path("FooTest.java"),
                test_type=TestType.UNIT,
                class_name="FooTest",
                test_methods=[
                    TestMethod(name="testFoo", body="a();"),
                    TestMethod(name="foo", body="b();"),
                ],
            )
        )

        assert "def test_foo(self):" in code
        assert "def test_foo_2(self):" in code

    def test_missing_body_is_skipped(self) -> None:
        """Test that a test without a known body does not pass."""
        lines = self.translator._translate_test_method_full(TestMethod(name="testFoo"))

        assert lines[1].startswith("    pytest.skip(")

    def test_generated_file_compiles_and_runs(self, tmp_path: Path) -> None:
        """Test that the methods belong to a class that pytest collects."""
        test_file = TestFile(
            path=Path("FooTest.java"), test_type=TestType.UNIT, class_name="FooTest"
        )
        compile(self.translator.translate_test_file(test_file), "empty", "exec")

        test_file.setup_methods = [TestMethod(name="setUp", body="print(1);")]
        test_file.test_methods = [
            TestMethod(name="testFoo", body="assertEquals(4, 2 + 2);"),
            TestMethod(name="testWrong", body="assertEquals(5, 2 + 2);"),
            TestMethod(
                name="testBar",
                annotations=["@Test(expected = ValueError.class)"],
                body='int("x");',
            ),
        ]
        test_file.teardown_methods = [TestMethod(name="tearDown", body="print(2);")]
        code = self.translator.translate_test_file(test_file)
        compile(code, "FooTest", "exec")
        (tmp_path / "test_foo.py").write_text(code)

        results = PytestRunner().run_test_suite(tmp_path)

        assert (results.passed_tests, results.failed_tests) == (2, 1)
