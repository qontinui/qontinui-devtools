"""
Integration tests for the hybrid translation system.
"""

import ast
import importlib
from pathlib import Path

import pytest

from qontinui_devtools.brobot_migration.core.models import (
    Dependency,
    MockUsage,
    TestFile,
    TestMethod,
    TestType,
)
from qontinui_devtools.brobot_migration.discovery.scanner import BrobotTestScanner
from qontinui_devtools.brobot_migration.execution.hybrid_test_translator import (
    HybridTestTranslator,
    TranslationError,
)
from qontinui_devtools.brobot_migration.execution.llm_test_translator import LLMTestTranslator
from qontinui_devtools.brobot_migration.execution.python_test_generator import PythonTestGenerator


class TestHybridTranslationIntegration:
    """Integration tests for the complete hybrid translation system."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.hybrid_translator = HybridTestTranslator()
        self.llm_translator = LLMTestTranslator()
        self.utility_translator = PythonTestGenerator()

    @pytest.mark.parametrize("translator_name", ["llm", "utility"])
    @pytest.mark.parametrize(
        ("test_type", "mock_usage", "expected"),
        [
            (TestType.UNIT, [], {"pytest"}),
            (TestType.INTEGRATION, [], {"pytest"}),
            (
                TestType.UNIT,
                [MockUsage(mock_type="spring_mock", mock_class="UserRepository")],
                {"pytest", "unittest.mock"},
            ),
        ],
        ids=["unit", "integration", "mocked"],
    )
    def test_generated_imports_resolve_and_are_used(
        self,
        translator_name: str,
        test_type: TestType,
        mock_usage: list[MockUsage],
        expected: set[str],
    ) -> None:
        test_file = TestFile(
            path=Path("UserServiceTest.java"),
            test_type=test_type,
            class_name="UserServiceTest",
            test_methods=[TestMethod(name="testUser", body="assertTrue(true);")],
            mock_usage=mock_usage,
        )

        if translator_name == "llm":
            code = self.llm_translator._ensure_required_imports("", test_file)
        else:
            code = self.utility_translator.generate_python_test_file(test_file)

        modules: set[str] = set()
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.Import):
                modules.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.add(node.module or "")
        assert modules == expected
        for module in modules:
            importlib.import_module(module)

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ('"""Migrated."""\n', "class TestA: pass"),
            ('"""Migrated.\n\nFrom Java."""\n', "import os"),
            ('"""Migrated."""\nfrom __future__ import annotations\n', "import os"),
            ("from __future__ import annotations\n", "class TestA: pass"),
            ("", 'class TestA:\n    """One."""\n\n    def test_a(self):\n        """Two."""'),
        ],
        ids=["one-line docstring", "docstring", "future", "only future", "none"],
    )
    def test_missing_import_is_inserted_at_the_top(
        self, before: str, after: str
    ) -> None:
        test_file = TestFile(
            path=Path("ATest.java"), test_type=TestType.UNIT, class_name="ATest"
        )

        code = self.llm_translator._ensure_required_imports(before + after, test_file)

        assert code == f"{before}import pytest\n{after}"
        compile(code, "a_test.py", "exec")

    def test_generated_imports_of_java_dependencies_resolve(self) -> None:
        java_imports = [
            "org.junit.jupiter.api.Assertions.*",
            "com.example.Calculator",
            "org.junit.jupiter.api.BeforeEach",
            "org.mockito.Mock",
            "java.util.List",
        ]
        scanner = BrobotTestScanner()
        test_file = TestFile(
            path=Path("CalculatorTest.java"),
            test_type=TestType.UNIT,
            class_name="CalculatorTest",
            dependencies=[
                Dependency(name, scanner._map_to_python_equivalent(name))
                for name in java_imports
            ],
        )

        code = "\n".join(self.utility_translator._generate_imports(test_file))

        exec(code, {})
        assert "# No Python equivalent for: com.example.Calculator" in code
        assert "BeforeEach" not in code

    def test_simple_test_translation_end_to_end(self) -> None:
        """Test complete translation of a simple test file."""
        test_file = TestFile(
            path=Path("CalculatorTest.java"),
            test_type=TestType.UNIT,
            class_name="CalculatorTest",
            package="com.example.calculator",
            test_methods=[
                TestMethod(
                    name="testAddition",
                    body="int result = calculator.add(2, 3);\nassertEquals(5, result);",
                ),
                TestMethod(
                    name="testSubtraction",
                    body="int result = calculator.subtract(5, 3);\nassertEquals(2, result);",
                ),
            ],
        )

        # Test utility translator
        utility_result = self.utility_translator.translate_test_file(test_file)
        assert "import pytest" in utility_result
        assert "class TestCalculator:" in utility_result
        assert "def test_addition(self):" in utility_result
        assert "def test_subtraction(self):" in utility_result

        # Without a client the LLM translator has nothing to translate with
        with pytest.raises(ValueError, match="LLM client not configured"):
            self.llm_translator.translate_test_file(test_file)

        # Test hybrid translator
        hybrid_result = self.hybrid_translator.translate_test_file(test_file)
        assert "import pytest" in hybrid_result
        assert "class TestCalculator:" in hybrid_result

        # Verify all results are valid Python
        for result in [utility_result, hybrid_result]:
            try:
                compile(result, "<string>", "exec")
            except SyntaxError as e:
                pytest.fail(f"Generated invalid Python syntax: {e}")

    def test_complex_test_with_mocks_translation(self) -> None:
        """Test translation of a complex test with mocks."""
        mock_usage = MockUsage(mock_type="spring_mock", mock_class="UserRepository")

        test_file = TestFile(
            path=Path("UserServiceTest.java"),
            test_type=TestType.INTEGRATION,
            class_name="UserServiceTest",
            package="com.example.service",
            mock_usage=[mock_usage],
            test_methods=[
                TestMethod(
                    name="testFindUser",
                    body="""
                    User mockUser = new User("test@example.com");
                    when(userRepository.findByEmail("test@example.com")).thenReturn(mockUser);

                    User result = userService.findUser("test@example.com");

                    assertEquals("test@example.com", result.getEmail());
                    verify(userRepository).findByEmail("test@example.com");
                    """,
                    mock_usage=[mock_usage],
                )
            ],
        )

        # The rule-based translation is invalid Python, and there is no client to ask
        with pytest.raises(TranslationError, match="LLM client not configured"):
            self.hybrid_translator.translate_test_file(test_file)

    def test_hybrid_translator_strategy_selection(self) -> None:
        """Test that hybrid translator selects appropriate strategy."""
        # Simple test should use utility
        simple_test = TestFile(
            path=Path("SimpleTest.java"),
            test_type=TestType.UNIT,
            class_name="SimpleTest",
            test_methods=[TestMethod(name="testSimple", body="assertTrue(true);")],
        )

        result = self.hybrid_translator.translate_test_file(simple_test)
        stats = self.hybrid_translator.get_translation_stats()

        # Should have attempted at least one translation
        assert stats["total_translations"] > 0
        assert isinstance(result, str)
        assert len(result) > 0

    def test_translation_validation(self) -> None:
        """Test that translation validation works correctly."""
        test_file = TestFile(
            path=Path("ValidationTest.java"),
            test_type=TestType.UNIT,
            class_name="ValidationTest",
            test_methods=[TestMethod(name="testValidation")],
        )

        # Generate translation
        result = self.utility_translator.translate_test_file(test_file)

        # Validate the result
        errors = self.utility_translator.validate_generated_file(result)

        # Should have no validation errors for a properly generated file
        assert errors == []

    def test_method_level_translation(self) -> None:
        """Test method-level translation functionality."""
        java_method = """
        @Test
        public void testCalculation() {
            Calculator calc = new Calculator();
            int result = calc.add(2, 3);
            assertEquals(5, result);
        }
        """

        # Test utility method translation
        utility_result = self.utility_translator.translate_test_method(java_method)
        assert isinstance(utility_result, str)

        # Test LLM method translation
        with pytest.raises(ValueError, match="LLM client not configured"):
            self.llm_translator.translate_test_method(java_method)

        # Test hybrid method translation
        hybrid_result = self.hybrid_translator.translate_test_method(java_method)
        assert "#             assertEquals(5, result);" in hybrid_result
        assert hybrid_result.splitlines()[-1].startswith("pytest.skip(")

    def test_assertion_translation(self) -> None:
        """Test assertion-level translation functionality."""
        java_assertions = [
            "assertEquals(expected, actual);",
            "assertTrue(condition);",
            "assertFalse(condition);",
            "assertNull(value);",
            "assertNotNull(value);",
        ]

        for assertion in java_assertions:
            # Test utility assertion translation
            utility_result = self.utility_translator.translate_assertions(assertion)
            assert isinstance(utility_result, str)

            # Test hybrid assertion translation
            hybrid_result = self.hybrid_translator.translate_assertions(assertion)
            assert hybrid_result == utility_result

    def test_translation_statistics_tracking(self) -> None:
        """Test that translation statistics are tracked correctly."""
        initial_stats = self.hybrid_translator.get_translation_stats()
        assert initial_stats["total_translations"] == 0

        # Perform some translations
        test_files = [
            TestFile(
                path=Path(f"Test{i}.java"),
                test_type=TestType.UNIT,
                class_name=f"Test{i}",
                test_methods=[TestMethod(name=f"testMethod{i}")],
            )
            for i in range(3)
        ]

        for test_file in test_files:
            self.hybrid_translator.translate_test_file(test_file)

        final_stats = self.hybrid_translator.get_translation_stats()
        assert final_stats["total_translations"] == 3
        assert "utility_success_rate" in final_stats
        assert "average_time" in final_stats

    def test_configuration_and_thresholds(self) -> None:
        """Test translator configuration and threshold adjustment."""
        # Test initial configuration
        assert self.hybrid_translator.utility_confidence_threshold == 0.8
        assert self.hybrid_translator.llm_confidence_threshold == 0.7

        # Test threshold configuration
        self.hybrid_translator.configure_thresholds(
            utility_threshold=0.9, llm_threshold=0.6
        )

        assert self.hybrid_translator.utility_confidence_threshold == 0.9
        assert self.hybrid_translator.llm_confidence_threshold == 0.6

        # Test stats reset
        self.hybrid_translator.reset_stats()
        stats = self.hybrid_translator.get_translation_stats()
        assert stats["total_translations"] == 0

    def test_error_handling_and_fallbacks(self) -> None:
        """Test error handling and fallback mechanisms."""
        # Create a test file that might cause issues
        problematic_test = TestFile(
            path=Path("ProblematicTest.java"),
            test_type=TestType.UNIT,
            class_name="ProblematicTest",
            test_methods=[TestMethod(name="testProblematic")],
        )

        # Translation should not raise exceptions, even with problematic input
        try:
            result = self.hybrid_translator.translate_test_file(problematic_test)
            assert isinstance(result, str)
            assert len(result) > 0
        except Exception as e:
            pytest.fail(f"Hybrid translator should handle errors gracefully: {e}")

    def test_file_path_generation(self) -> None:
        """Test Python file path generation."""
        test_file = TestFile(
            path=Path("com/example/service/UserServiceTest.java"),
            test_type=TestType.UNIT,
            class_name="UserServiceTest",
            package="com.example.service",
        )

        target_dir = Path("/target/tests")
        generated_path = self.utility_translator.generate_test_file_path(
            test_file, target_dir
        )

        expected_path = (
            target_dir / "com" / "example" / "service" / "test_userservice.py"
        )
        assert generated_path == expected_path
