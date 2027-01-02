"""
Unit tests for AssertionConverter.
"""

from unittest.mock import Mock

import pytest

from qontinui_devtools.brobot_migration.translation.assertion_converter import AssertionConverter


class TestAssertionConverter:
    """Test cases for AssertionConverter."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.converter = AssertionConverter()

    def test_assert_true_conversion(self) -> None:
        """Test assertTrue conversion."""
        # Simple assertTrue
        result = self.converter.convert_assertion("assertTrue(condition)")
        assert result == "assert condition"

        # assertTrue with message
        result = self.converter.convert_assertion(
            'assertTrue(condition, "Error message")'
        )
        assert result == 'assert condition, "Error message"'

        # assertTrue with complex condition
        result = self.converter.convert_assertion(
            "assertTrue(user.isValid() && user.isActive())"
        )
        assert result == "assert user.isValid() && user.isActive()"

    def test_assert_false_conversion(self) -> None:
        """Test assertFalse conversion."""
        # Simple assertFalse
        result = self.converter.convert_assertion("assertFalse(condition)")
        assert result == "assert not condition"

        # assertFalse with message
        result = self.converter.convert_assertion(
            'assertFalse(condition, "Should be false")'
        )
        assert result == 'assert not condition, "Should be false"'

    def test_assert_equals_conversion(self) -> None:
        """Test assertEquals conversion."""
        # Simple assertEquals
        result = self.converter.convert_assertion("assertEquals(expected, actual)")
        assert result == "assert actual == expected"

        # assertEquals with message
        result = self.converter.convert_assertion(
            'assertEquals(5, result, "Values should match")'
        )
        assert result == 'assert result == 5, "Values should match"'

        # assertEquals with string values
        result = self.converter.convert_assertion('assertEquals("expected", actual)')
        assert result == 'assert actual == "expected"'

    def test_assert_not_equals_conversion(self) -> None:
        """Test assertNotEquals conversion."""
        result = self.converter.convert_assertion("assertNotEquals(unexpected, actual)")
        assert result == "assert actual != unexpected"

        result = self.converter.convert_assertion(
            'assertNotEquals(null, result, "Should not be null")'
        )
        assert result == 'assert result != null, "Should not be null"'

    def test_assert_null_conversion(self) -> None:
        """Test assertNull conversion."""
        result = self.converter.convert_assertion("assertNull(value)")
        assert result == "assert value is None"

        result = self.converter.convert_assertion(
            'assertNull(result, "Should be null")'
        )
        assert result == 'assert result is None, "Should be null"'

    def test_assert_not_null_conversion(self) -> None:
        """Test assertNotNull conversion."""
        result = self.converter.convert_assertion("assertNotNull(value)")
        assert result == "assert value is not None"

        result = self.converter.convert_assertion(
            'assertNotNull(user, "User should exist")'
        )
        assert result == 'assert user is not None, "User should exist"'

    def test_assert_same_conversion(self) -> None:
        """Test assertSame conversion."""
        result = self.converter.convert_assertion("assertSame(expected, actual)")
        assert result == "assert actual is expected"

        result = self.converter.convert_assertion(
            'assertSame(instance1, instance2, "Should be same object")'
        )
        assert result == 'assert instance2 is instance1, "Should be same object"'

    def test_assert_not_same_conversion(self) -> None:
        """Test assertNotSame conversion."""
        result = self.converter.convert_assertion("assertNotSame(obj1, obj2)")
        assert result == "assert obj2 is not obj1"

    def test_assert_array_equals_conversion(self) -> None:
        """Test assertArrayEquals conversion."""
        result = self.converter.convert_assertion(
            "assertArrayEquals(expectedArray, actualArray)"
        )
        assert result == "assert list(actualArray) == list(expectedArray)"

        result = self.converter.convert_assertion(
            'assertArrayEquals(expected, actual, "Arrays should match")'
        )
        assert result == 'assert list(actual) == list(expected), "Arrays should match"'

    def test_assert_throws_conversion(self) -> None:
        """Test assertThrows conversion."""
        result = self.converter.convert_assertion(
            "assertThrows(IllegalArgumentException.class, () -> method.call())"
        )
        expected = "with pytest.raises(IllegalArgumentException):\n    method.call()"
        assert result == expected

        # Test with method reference
        result = self.converter.convert_assertion(
            "assertThrows(RuntimeException.class, service::throwException)"
        )
        expected = "with pytest.raises(RuntimeException):\n    service.throwException()"
        assert result == expected

    def test_assert_timeout_runs_a_method_reference(self) -> None:
        """Test that the converted code calls what JUnit would call."""
        result = self.converter.convert_assertion(
            "assertTimeout(Duration.ofSeconds(1), service::load);"
        )

        assert result == (
            "# @pytest.mark.timeout(Duration.ofSeconds(1))\nservice.load()"
        )

    def test_assert_does_not_throw_conversion(self) -> None:
        """Test assertDoesNotThrow conversion."""
        result = self.converter.convert_assertion(
            "assertDoesNotThrow(() -> method.call())"
        )
        assert result == "method.call()"

        result = self.converter.convert_assertion(
            "assertDoesNotThrow(service::safeMethod)"
        )
        assert result == "service.safeMethod()"

    def test_fail_conversion(self) -> None:
        """Test fail() conversion."""
        result = self.converter.convert_assertion("fail()")
        assert result == "pytest.fail()"

        result = self.converter.convert_assertion('fail("Test failed")')
        assert result == 'pytest.fail("Test failed")'

    def test_hamcrest_assert_that_conversion(self) -> None:
        """Test assertThat with Hamcrest matchers."""
        # is(equalTo(value))
        result = self.converter.convert_assertion(
            "assertThat(actual, is(equalTo(expected)))"
        )
        assert result == "assert actual == expected"

        # is(value)
        result = self.converter.convert_assertion("assertThat(result, is(5))")
        assert result == "assert result == 5"

        # equalTo(value)
        result = self.converter.convert_assertion(
            "assertThat(name, equalTo(expectedName))"
        )
        assert result == "assert name == expectedName"

        # nullValue()
        result = self.converter.convert_assertion("assertThat(value, nullValue())")
        assert result == "assert value is None"

        # notNullValue()
        result = self.converter.convert_assertion("assertThat(user, notNullValue())")
        assert result == "assert user is not None"

        # hasSize(n)
        result = self.converter.convert_assertion("assertThat(list, hasSize(3))")
        assert result == "assert len(list) == 3"

        # empty()
        result = self.converter.convert_assertion("assertThat(collection, empty())")
        assert result == "assert len(collection) == 0"

        # containsString(str)
        result = self.converter.convert_assertion(
            'assertThat(text, containsString("hello"))'
        )
        assert result == 'assert "hello" in text'

        # startsWith(str)
        result = self.converter.convert_assertion(
            'assertThat(text, startsWith("prefix"))'
        )
        assert result == 'assert text.startswith("prefix")'

        # endsWith(str)
        result = self.converter.convert_assertion(
            'assertThat(text, endsWith("suffix"))'
        )
        assert result == 'assert text.endswith("suffix")'

        # greaterThan(value)
        result = self.converter.convert_assertion("assertThat(number, greaterThan(10))")
        assert result == "assert number > 10"

        # lessThan(value)
        result = self.converter.convert_assertion("assertThat(number, lessThan(100))")
        assert result == "assert number < 100"

        # instanceOf(Class.class)
        result = self.converter.convert_assertion(
            "assertThat(obj, instanceOf(String.class))"
        )
        assert result == "assert isinstance(obj, String)"

        # not(matcher)
        result = self.converter.convert_assertion(
            "assertThat(value, not(equalTo(unwanted)))"
        )
        assert result == "assert not (value == unwanted)"

    def test_parameter_extraction(self) -> None:
        """Test parameter extraction from assertion calls."""
        # Simple parameters
        params, message = self.converter._extract_assertion_params(
            "assertTrue(condition)", "assertTrue"
        )
        assert params == ["condition"]
        assert message is None

        # Parameters with message
        params, message = self.converter._extract_assertion_params(
            'assertEquals(5, result, "Error")', "assertEquals"
        )
        assert params == ["5", "result"]
        assert message == '"Error"'

        # Complex parameters with nested calls
        params, message = self.converter._extract_assertion_params(
            "assertEquals(service.getValue(), result.getActual())", "assertEquals"
        )
        assert params == ["service.getValue()", "result.getActual()"]
        assert message is None

    def test_parameter_splitting(self) -> None:
        """Test parameter splitting with complex expressions."""
        # Nested method calls
        params = self.converter._split_parameters(
            "service.getValue(), result.getActual()"
        )
        assert params == ["service.getValue()", "result.getActual()"]

        # String parameters with commas
        params = self.converter._split_parameters('"Hello, world", "Another, string"')
        assert params == ['"Hello, world"', '"Another, string"']

        # Nested parentheses
        params = self.converter._split_parameters(
            "method(param1, param2), otherMethod()"
        )
        assert params == ["method(param1, param2)", "otherMethod()"]

    def test_string_literal_detection(self) -> None:
        """Test string literal detection."""
        assert self.converter._is_string_literal('"Hello"') is True
        assert self.converter._is_string_literal("'World'") is True
        assert self.converter._is_string_literal("variable") is False
        assert self.converter._is_string_literal("123") is False

    def test_lambda_body_extraction(self) -> None:
        """Test lambda expression body extraction."""
        # Simple lambda
        result = self.converter._extract_lambda_body("() -> method.call()")
        assert result == "method.call()"

        # Lambda with parameters
        result = self.converter._extract_lambda_body("(x) -> x.process()")
        assert result == "x.process()"

        # Method reference
        result = self.converter._extract_lambda_body("service::processData")
        assert result == "service.processData()"

    def test_multiple_assertions_conversion(self) -> None:
        """Test converting multiple assertion lines."""
        assertions = [
            "assertTrue(condition1)",
            "assertEquals(expected, actual)",
            "assertNotNull(result)",
        ]

        converted = self.converter.convert_multiple_assertions(assertions)

        expected = [
            "assert condition1",
            "assert actual == expected",
            "assert result is not None",
        ]

        assert converted == expected

    def test_custom_assertion_extraction(self) -> None:
        """Test extraction of custom assertion methods."""
        test_code = """
        public class TestClass {
            @Test
            public void testMethod() {
                assertTrue(condition);
                assertUserIsValid(user);
                assertCustomCondition(value1, value2);
            }

            private void assertUserIsValid(User user) {
                assertTrue(user != null);
                assertTrue(user.isActive());
            }

            private static void assertCustomCondition(String val1, String val2) {
                assertEquals(val1, val2);
            }
        }
        """

        custom_assertions = self.converter.extract_custom_assertion_methods(test_code)
        assert "assertUserIsValid" in custom_assertions
        assert "assertCustomCondition" in custom_assertions
        assert (
            "assertTrue" not in custom_assertions
        )  # Standard assertion should not be included

    def test_custom_assertion_conversion(self) -> None:
        """Test conversion of custom assertion method calls."""
        result = self.converter.convert_custom_assertion(
            "assertUserIsValid(user)", "assertUserIsValid"
        )
        assert result == "self.assert_user_is_valid(user)"

        result = self.converter.convert_custom_assertion(
            "assertCustomCondition(val1, val2)", "assertCustomCondition"
        )
        assert result == "self.assert_custom_condition(val1, val2)"

    def test_camel_to_snake_conversion(self) -> None:
        """Test camelCase to snake_case conversion."""
        assert (
            self.converter._camel_to_snake("assertUserIsValid")
            == "assert_user_is_valid"
        )
        assert (
            self.converter._camel_to_snake("assertCustomCondition")
            == "assert_custom_condition"
        )
        assert self.converter._camel_to_snake("simpleAssert") == "simple_assert"

    def test_semicolon_removal(self) -> None:
        """Test that semicolons are properly removed."""
        result = self.converter.convert_assertion("assertTrue(condition);")
        assert result == "assert condition"

        result = self.converter.convert_assertion("assertEquals(expected, actual);")
        assert result == "assert actual == expected"

    def test_complex_assertion_scenarios(self) -> None:
        """Test complex real-world assertion scenarios."""
        # Assertion with method chaining
        result = self.converter.convert_assertion(
            "assertTrue(user.getProfile().isActive())"
        )
        assert result == "assert user.getProfile().isActive()"

        # Assertion with boolean operations
        result = self.converter.convert_assertion(
            "assertTrue(condition1 && condition2 || condition3)"
        )
        assert result == "assert condition1 && condition2 || condition3"

        # Nested method calls in assertEquals
        result = self.converter.convert_assertion(
            "assertEquals(service.getExpectedValue(), processor.calculateResult())"
        )
        assert (
            result == "assert processor.calculateResult() == service.getExpectedValue()"
        )

        # Nested Hamcrest matcher
        result = self.converter.convert_assertion(
            "assertThat(users, hasSize(greaterThan(0)))"
        )
        assert result == "assert len(users) > 0"

    def assert_converted(self, *cases: tuple[str, str]) -> None:
        for java, python in cases:
            assert self.converter.convert_assertion(java) == python

    def assert_unconverted(self, *cases: str) -> None:
        for java in cases:
            assert self.converter.convert_assertion(java) == java

    def test_junit4_message_comes_first(self) -> None:
        """Test that the message is not taken for the checked value."""
        self.assert_converted(
            ('assertTrue("msg", isOk())', 'assert isOk(), "msg"'),
            ('assertNotNull("msg", x)', 'assert x is not None, "msg"'),
            ('assertNotEquals("msg", a, 5)', 'assert 5 != a, "msg"'),
            ('assertThat("msg", x, is(3))', 'assert x == 3, "msg"'),
        )

    def test_ambiguous_arguments_stay_unconverted(self) -> None:
        """Test that neither end is guessed to be the message."""
        self.assert_unconverted(
            'assertNotEquals("msg", x, "Bob")',
            'assertNotEquals("ERROR", status, "status for " + name)',
            'assertNotEquals("ERROR", status, message)',
            'assertNotSame("ERROR", status, message)',
            'assertNotEquals(message, status, "ERROR")',
            "assertNotEquals(message, status, 0.5)",
            "assertTrue(first, second)",
            'assertTrue("a".equals(s) || t == "b", second)',
            "assertEquals(a, b, third)",
        )

    def test_negated_matcher_variable_stays_unconverted(self) -> None:
        """Test that a variable, which may hold a matcher, is not compared."""
        self.assert_unconverted(
            "assertThat(x, not(m))",
            "assertThat(x, not(is(m)))",
            "assertThat(x, is(not(m)))",
            "assertThat(x, not(hasSize(m)))",
        )
        self.assert_converted(
            ("assertThat(x, not(5))", "assert not (x == 5)"),
            ('assertThat(x, not("a"))', 'assert not (x == "a")'),
            ("assertThat(x, not(equalTo(m)))", "assert not (x == m)"),
        )

    _ERROR_CHECK = "assert not isinstance(raised.value, (AssertionError, NameError))"

    def _expected_exception(self, java_code: str) -> str:
        return self.converter.convert_assertion(
            f"assertThrows(Exception.class, () -> {java_code})"
        )

    @pytest.mark.parametrize(
        "assertion",
        [
            "assertEquals(1, x)",
            "assertEquals(x, 1, y, z)",
            "assertCustom(x)",
            "verify(m).bar()",
            "Mockito.verify(m).bar()",
            "Mockito.verify(m, times(1)).bar()",
            "org.mockito.Mockito.verify(m).bar()",
            "Mockito.verifyNoInteractions(m)",
            "inOrder.verify(m).bar()",
            "BDDMockito.then(m).should().bar()",
            "then(m).should().bar()",
            "if (x) Assert.fail()",
            'Assertions.fail("no error")',
            "Assert.<User>fail()",
            "Assertions.failBecauseExceptionWasNotThrown(Foo.class)",
            "throw new AssertionError()",
            "this.fail()",
            "checkUser(user)",
            "Mockito\n    .verify(m).bar()",
            "scope.verify(() -> Foo.bar())",
            "scope.verify(Foo::bar)",
            "EasyMock.verify(m)",
            "WireMock.verify(Foo.request())",
            "StepVerifier.create(f).verify(timeout)",
            "mvc.perform(request).andExpect(result)",
            "new Verifications() {{ m.bar(); }}",
            "helper.checkUser(user)",
            "Check.that(a).is(b)",
            "Verify.verify(x)",
            "CustomAssert.equal(a, b)",
        ],
    )
    def test_expected_exception_is_not_the_error_of_an_assertion(
        self, assertion: str
    ) -> None:
        """Test that the converted code fails if the code under test throws nothing."""
        code = self._expected_exception(f"{{ service.run(); {assertion}; }}")

        with pytest.raises((AssertionError, SyntaxError, pytest.fail.Exception)):
            exec(code, {"pytest": pytest, "service": Mock()})

    def test_expected_exception_is_not_a_failed_assertion(self) -> None:
        """Test a helper that exists, and a converted assertion."""
        helper = Mock()
        helper.checkUser.side_effect = AssertionError

        for java_code in ("helper.checkUser(1)", "assertEquals(1, 2)"):
            code = self._expected_exception(java_code)
            assert code.startswith("with pytest.raises(Exception)")
            with pytest.raises(AssertionError):
                exec(code, {"pytest": pytest, "helper": helper})

    def test_expected_exception_of_the_code_under_test(self) -> None:
        """Test that the converted code passes if the Java test does."""
        service = Mock()
        service.run.side_effect = ValueError

        code = self._expected_exception("{ service.start(); service.run(); }")
        exec(code, {"pytest": pytest, "service": service})

        with pytest.raises(AssertionError):
            exec(code, {"pytest": pytest})

    @pytest.mark.parametrize(
        "code",
        [
            "svc.verify(x)",
            "future.fail(e)",
            "promise.then(f)",
            "parser.expect(TOKEN)",
            "policy.shouldRetry(x)",
            "signature.verify()",
            "tx.then()",
            "result.expectedValue()",
            'svc.run("list.get(0)")',
            "svc.run(int.class, format)",
            "items.list(x)",
            "svc.run(new Object())",
            "svc.run(/* list.get(0) */ x)",
        ],
    )
    def test_expected_exception_of_any_call(self, code: str) -> None:
        """Test that a name that looks like an assertion makes no difference."""
        self.assert_converted(
            (
                f"assertThrows(Exception.class, () -> {code})",
                f"with pytest.raises(Exception) as raised:\n    {code}\n"
                f"{self._ERROR_CHECK}",
            )
        )

    def test_expected_exception_inside_another(self) -> None:
        """Test that each block checks its own error, three levels deep."""
        bad, good = Mock(), Mock()
        bad.run.side_effect = ValueError
        names = {"pytest": pytest, "bad": bad, "good": good}
        inner = "assertThrows(Exception.class, () -> bad.run())"
        middle = f"assertThrows(Exception.class, () -> {{ {inner}; bad.run(); }})"

        exec(self._expected_exception(f"{{ {middle}; bad.run(); }}"), names)
        for java_code in (
            f"{{ {inner}; assertEquals(1, 2); }}",
            f"{{ {inner}; checkUser(1); }}",
            f"{{ {middle}; assertEquals(1, 2); }}",
            f"assertThrows(Exception.class, () -> {{ {inner}; assertEquals(1, 2); }})",
        ):
            with pytest.raises(AssertionError):
                exec(self._expected_exception(java_code), names)

    def test_expected_exception_keeps_a_variable_of_the_test(self) -> None:
        """Test that the error is not stored in a name that the code uses."""
        service = Mock()
        service.run.side_effect = lambda value: value.fail()
        code = self._expected_exception("service.run(raised)")

        with pytest.raises(pytest.fail.Exception):
            exec(code, {"pytest": pytest, "service": service, "raised": Mock()})

    def test_expected_exception_of_a_python_name(self) -> None:
        """Test names whose error in Python is no NameError."""
        self.assert_unconverted(
            "assertThrows(Exception.class, () -> list.get(5))",
            "assertThrows(Exception.class, () -> format(null))",
            "assertThrows(Exception.class, () -> super.run())",
            "assertThrows(Exception.class, () -> self.run())",
            "assertThrows(Exception.class, () -> svc.run(List.of(1)))",
            "assertThrows(Exception.class, () -> svc.run(Map.of(1, 2)))",
            "assertThrows(Exception.class, () -> svc.run(Set.of()))",
            "assertThrows(Exception.class, List::of)",
            "assertThrows(Exception.class, () -> raised.run())",
            "assertThrows(Exception.class, list::clear)",
            "assertThrows(Exception.class, this::run)",
        )
        self.assert_converted(
            (
                "assertThrows(IOException.class, () -> list.get(5))",
                "with pytest.raises(IOException):\n    list.get(5)",
            )
        )

    def test_string_as_the_last_value(self) -> None:
        """Test that a string is a value while no argument is left over."""
        self.assert_converted(
            ('assertEquals(user.getName(), "Bob")', 'assert "Bob" == user.getName()')
        )

    def test_tolerance(self) -> None:
        """Test that the third number is the allowed difference."""
        self.assert_converted(
            ("assertEquals(1.0, x, 0.01)", "assert x == pytest.approx(1.0, abs=0.01)"),
            (
                'assertEquals("msg", 1.0, x, 1e-3)',
                'assert x == pytest.approx(1.0, abs=1e-3), "msg"',
            ),
        )

    def test_operands_keep_their_precedence(self) -> None:
        """Test that the operator added by the conversion applies to all of an operand."""
        self.assert_converted(
            ("assertFalse(a || b)", "assert not (a || b)"),
            ("assertEquals(a == b, c)", "assert c == (a == b)"),
        )

    def test_split_ignores_strings_braces_and_type_arguments(self) -> None:
        """Test that only the commas between arguments separate them."""
        self.assert_converted(
            ('assertEquals("a, b)", x)', 'assert x == "a, b)"'),
            ("assertEquals(add(1, 2), 3)", "assert 3 == add(1, 2)"),
            ("assertEquals(new int[]{1, 2}, x)", "assert x == new int[]{1, 2}"),
            (
                "assertEquals(new HashMap<String, Integer>(), x)",
                "assert x == new HashMap<String, Integer>()",
            ),
            ('assertTrue(a < b, "b > c")', 'assert a < b, "b > c"'),
        )

    def test_only_a_whole_call_is_converted(self) -> None:
        """Test that a JUnit name inside other code does not select a conversion."""
        self.assert_unconverted(
            "service.failover()",
            "X e = assertThrows(A.class, () -> f())",
            "assertTrue(x) || other()",
            "assertEquals(1, 2); other()",
        )
        self.assert_converted(
            (
                "assertThrows(X.class, () -> assertTrue(y))",
                "with pytest.raises(X):\n    assert y",
            ),
            (
                "assertTimeoutPreemptively(limit, () -> load())",
                "# @pytest.mark.timeout(limit)\nload()",
            ),
            ("Assertions.assertTrue(x)", "assert x"),
        )

    def test_several_assertions_on_a_line(self) -> None:
        """Test that each assertion of a line is kept."""
        self.assert_converted(
            ("assertEquals(1, 2); assertTrue(x);", "assert 2 == 1\nassert x"),
            ("assertTrue(x); // why", "assert x\n# why"),
        )

    def test_executables_are_run(self) -> None:
        """Test that the code runs what JUnit runs, and ends where the lambda ends."""
        self.assert_converted(
            (
                "assertThrows(Exception.class, Foo::new)",
                "with pytest.raises(Exception) as raised:\n    Foo()\n"
                f"{self._ERROR_CHECK}",
            ),
            ("assertDoesNotThrow(executable)", "executable()"),
            ("assertDoesNotThrow(() -> { a(); return b(); })", "a()\nb()"),
        )
        self.assert_unconverted(
            "assertThrows(Exception.class, int[]::new)",
            "assertThrows(Exception.class, () -> assertThat(x, custom(1)))",
        )

    def test_unknown_matchers_stay_unconverted(self) -> None:
        """Test that a matcher is not compared with the value it should match."""
        self.assert_unconverted(
            "assertThat(x, contains(1, 2))",
            "assertThat(x, is(everyItem(y)))",
            "assertThat(x).isEqualTo(1).isNotNull()",
            "assertLinesMatch(a, b)",
        )
        self.assert_converted(
            ("assertThat(x, is(not(nullValue())))", "assert not (x is None)"),
            ("assertThat(x).isEqualTo(y)", "assert x == y"),
        )
