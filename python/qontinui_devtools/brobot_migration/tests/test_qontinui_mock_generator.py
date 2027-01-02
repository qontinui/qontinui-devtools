"""
Unit tests for QontinuiMockGenerator.
"""

import inspect
from typing import Any, cast
from unittest.mock import Mock

import pytest

from qontinui_devtools.brobot_migration.core.models import GuiModel, MockUsage
from qontinui_devtools.brobot_migration.mocks.qontinui_mock_generator import QontinuiMockGenerator


class TestQontinuiMockGenerator:
    """Test cases for QontinuiMockGenerator."""

    def setup_method(self) -> None:
        """Set up test fixtures."""
        self.generator = QontinuiMockGenerator()

    def test_initialization(self) -> None:
        """Test generator initialization."""
        assert self.generator is not None
        assert len(self.generator.mock_class_mapping) > 0
        assert len(self.generator.action_mapping) > 0
        assert "BrobotMock" in self.generator.mock_class_mapping
        assert "click" in self.generator.action_mapping

    def test_create_annotation_mock(self) -> None:
        """Test creation of annotation-based mock."""
        mock_usage = MockUsage(
            mock_type="brobot_annotation_mock",
            mock_class="BrobotMock",
            configuration={"annotation": "@Mock", "field_name": "brobotMock"},
        )

        mock_code = self.generator.create_equivalent_mock(mock_usage)

        assert "pytest.fixture" in mock_code
        assert "brobotMock" in mock_code
        assert "QontinuiMock" in mock_code
        assert "Mock(name=" in mock_code

    def test_create_programmatic_mock(self) -> None:
        """Test creation of programmatic mock."""
        mock_usage = MockUsage(
            mock_type="brobot_programmatic_mock",
            mock_class="StateObject",
            configuration={
                "variable_name": "stateObj",
                "creation_line": "mock(StateObject.class)",
            },
        )

        mock_code = self.generator.create_equivalent_mock(mock_usage)

        assert "stateObj" in mock_code
        assert "QontinuiState" in mock_code
        assert "Mock(name=" in mock_code
        assert "configure_mock" in mock_code

    def test_create_state_mock(self) -> None:
        """Test creation of state object mock."""
        mock_usage = MockUsage(
            mock_type="brobot_state_mock",
            mock_class="StateObject",
            configuration={"variable_name": "loginState", "state_simulation": True},
        )

        mock_code = self.generator.create_equivalent_mock(mock_usage)

        assert "loginState" in mock_code
        assert "Mock(spec=State)" in mock_code
        assert "mock_get_element" in mock_code
        assert "elements" in mock_code
        assert "is_active" in mock_code

    def test_create_gui_model_mock(self) -> None:
        """Test creation of GUI model mock."""
        mock_usage = MockUsage(
            mock_type="brobot_gui_model",
            mock_class="GuiModel",
            configuration={
                "elements": {
                    "loginButton": "buttonConfig",
                    "passwordField": "fieldConfig",
                },
                "actions": ["click", "type"],
                "state_properties": {"active": True},
            },
        )

        mock_code = self.generator.create_equivalent_mock(mock_usage)

        assert "GuiModelMock" in mock_code
        assert "add_element" in mock_code
        assert "add_action" in mock_code
        assert "loginButton" in mock_code
        assert "passwordField" in mock_code
        assert "click" in mock_code
        assert "type_text" in mock_code  # Mapped from 'type'

    def test_create_test_environment_mock(self) -> None:
        """Test creation of test environment mock."""
        mock_usage = MockUsage(
            mock_type="brobot_test_environment",
            mock_class="BrobotTestEnvironment",
            configuration={"test_annotation": True, "gui_simulation": True},
        )

        mock_code = self.generator.create_equivalent_mock(mock_usage)

        assert "pytest.fixture" in mock_code
        assert "QontinuiTestEnvironment" in mock_code
        assert "setup_gui_simulation" in mock_code
        assert "cleanup" in mock_code
        assert "StateManager" in mock_code

    def test_preserve_state_simulation(self) -> None:
        """Test preservation of GUI state simulation."""
        gui_model = GuiModel(
            model_name="LoginState",
            elements={"loginButton": "buttonConfig", "usernameField": "fieldConfig"},
            actions=["click", "type", "hover"],
            state_properties={"active": True, "visible": True},
        )

        simulation_code = self.generator.preserve_state_simulation(gui_model)

        assert "MockState" in simulation_code
        assert "GuiSimulator" in simulation_code
        assert "LoginState" in simulation_code
        assert "loginButton" in simulation_code
        assert "usernameField" in simulation_code
        assert "click" in simulation_code
        assert "type_text" in simulation_code  # Mapped action
        assert "hover" in simulation_code

    def test_action_mapping(self) -> None:
        """Test action mapping from Brobot to Qontinui."""
        test_cases = [
            ("click", "click"),
            ("doubleClick", "double_click"),
            ("rightClick", "right_click"),
            ("type", "type_text"),
            ("getText", "get_text"),
            ("isVisible", "is_visible"),
            ("waitFor", "wait_for"),
            ("find", "find_element"),
            ("findAll", "find_all_elements"),
        ]

        for brobot_action, expected_qontinui_action in test_cases:
            assert (
                self.generator.action_mapping[brobot_action] == expected_qontinui_action
            )

    def test_mock_class_mapping(self) -> None:
        """Test mock class mapping from Brobot to Qontinui."""
        test_cases = [
            ("BrobotMock", "QontinuiMock"),
            ("StateObject", "QontinuiState"),
            ("ActionMock", "QontinuiActionMock"),
            ("RegionMock", "QontinuiRegionMock"),
            ("ImageMock", "QontinuiImageMock"),
        ]

        for brobot_class, expected_qontinui_class in test_cases:
            assert (
                self.generator.mock_class_mapping[brobot_class]
                == expected_qontinui_class
            )

    def test_generate_imports(self) -> None:
        """Test import generation for different mock types."""
        # Test state mock imports
        state_mock = MockUsage(mock_type="brobot_state_mock", mock_class="StateObject")

        imports = self.generator._generate_imports(state_mock)
        assert "from unittest.mock import Mock" in imports
        assert "from qontinui.state_management.models import Element, State" in imports

        # Test test environment imports
        env_mock = MockUsage(
            mock_type="brobot_test_environment", mock_class="BrobotTestEnvironment"
        )

        imports = self.generator._generate_imports(env_mock)
        assert "import pytest" in imports
        assert "from qontinui.persistence.state_manager import StateManager" in imports

    def test_create_mock_behavior_mapping(self) -> None:
        """Test creation of behavior mapping."""
        mock_usage = MockUsage(
            mock_type="brobot_state_mock",
            mock_class="StateObject",
            configuration={
                "setup_code": "when(mock.action()).thenReturn(true)",
                "actions": ["click", "type"],
            },
        )

        qontinui_code = "mock_code_here"
        behavior_mapping = self.generator.create_mock_behavior_mapping(
            mock_usage, qontinui_code
        )

        assert "setup" in behavior_mapping
        assert "actions" in behavior_mapping
        assert "assertions" in behavior_mapping

        # Check action mappings
        assert cast(dict, behavior_mapping["actions"])["click"] == "click"
        assert cast(dict, behavior_mapping["actions"])["type"] == "type_text"

    def test_map_setup_behavior(self) -> None:
        """Test mapping of setup behavior patterns."""
        brobot_setup = (
            "when(mock.performAction()).thenReturn(true); verify(mock).performAction();"
        )

        qontinui_setup = self.generator._map_setup_behavior(brobot_setup)

        assert ".return_value =" in qontinui_setup
        assert "assert mock.performAction.call_args_list.count(call()) == 1" in (
            qontinui_setup
        )
        assert "Mockito." not in qontinui_setup

    def test_generate_element_mocks(self) -> None:
        """Test generation of element mocks."""
        gui_model = GuiModel(
            model_name="TestModel",
            elements={"button1": "config1", "field1": "config2"},
            actions=["click", "type"],
        )

        element_code = self.generator._generate_element_mocks(gui_model)

        assert "button1_mock" in element_code
        assert "field1_mock" in element_code
        assert "Mock(spec=Element)" in element_code
        assert "is_visible" in element_code
        assert "click" in element_code
        assert "type_text" in element_code  # Mapped action

    def test_generate_action_simulation(self) -> None:
        """Test generation of action simulation code."""
        gui_model = GuiModel(
            model_name="TestModel", actions=["click", "doubleClick", "type"]
        )

        action_code = self.generator._generate_action_simulation(gui_model)

        assert "ActionSimulator" in action_code
        assert "simulate_action" in action_code
        assert "action_history" in action_code
        assert "'click': 'click'" in action_code
        assert "'doubleClick': 'double_click'" in action_code
        assert "'type': 'type_text'" in action_code

    def test_generate_integration_test_setup(self) -> None:
        """Test generation of integration test setup."""
        mock_usages = [
            MockUsage(mock_type="brobot_state_mock", mock_class="StateObject"),
            MockUsage(mock_type="brobot_programmatic_mock", mock_class="ActionMock"),
        ]

        setup_code = self.generator.generate_integration_test_setup(mock_usages)

        assert "IntegratedMockEnvironment" in setup_code
        assert "pytest.fixture" in setup_code
        assert "mock_0_stateobject" in setup_code
        assert "mock_1_actionmock" in setup_code
        assert "QontinuiState" in setup_code
        assert "QontinuiActionMock" in setup_code

    def test_empty_gui_model_handling(self) -> None:
        """Test handling of empty GUI models."""
        empty_gui_model = GuiModel(model_name="EmptyModel")

        simulation_code = self.generator.preserve_state_simulation(empty_gui_model)

        # Should still generate basic structure
        assert "MockState" in simulation_code
        assert "GuiSimulator" in simulation_code
        assert "EmptyModel" in simulation_code

    def test_unknown_mock_type_handling(self) -> None:
        """Test handling of unknown mock types."""
        unknown_mock = MockUsage(
            mock_type="unknown_mock_type", mock_class="UnknownClass"
        )

        mock_code = self.generator.create_equivalent_mock(unknown_mock)

        # Should generate generic mock
        assert "Generic Qontinui mock" in mock_code
        assert "Mock(name=" in mock_code

    def test_complex_gui_model_simulation(self) -> None:
        """Test complex GUI model with multiple elements and actions."""
        complex_gui_model = GuiModel(
            model_name="ComplexLoginForm",
            elements={
                "usernameField": {"type": "input", "placeholder": "Username"},
                "passwordField": {"type": "password", "placeholder": "Password"},
                "loginButton": {"type": "button", "text": "Login"},
                "rememberCheckbox": {"type": "checkbox", "label": "Remember me"},
            },
            actions=["click", "type", "hover", "isVisible", "getText"],
            state_properties={"active": True, "form_valid": False, "login_attempts": 0},
        )

        simulation_code = self.generator.preserve_state_simulation(complex_gui_model)

        # Check all elements are included
        for element_name in complex_gui_model.elements:
            assert element_name in simulation_code

        # Check all actions are mapped
        for action in complex_gui_model.actions:
            expected_action = self.generator.action_mapping.get(action, action)
            assert expected_action in simulation_code

        # Check state properties
        for prop_name in complex_gui_model.state_properties:
            assert prop_name in simulation_code

    def test_get_qontinui_mock_classes(self) -> None:
        """Test retrieval of Qontinui mock class mappings."""
        mappings = self.generator.get_qontinui_mock_classes()

        assert isinstance(mappings, dict)
        assert len(mappings) > 0
        assert "BrobotMock" in mappings
        assert mappings["BrobotMock"] == "QontinuiMock"

    def test_get_action_mappings(self) -> None:
        """Test retrieval of action mappings."""
        mappings = self.generator.get_action_mappings()

        assert isinstance(mappings, dict)
        assert len(mappings) > 0
        assert "click" in mappings
        assert mappings["type"] == "type_text"

    def test_assertion_behavior_mapping(self) -> None:
        """Test mapping of assertion behaviors."""
        mock_usage = MockUsage(
            mock_type="brobot_programmatic_mock", mock_class="BrobotMock"
        )

        assertion_mapping = self.generator._map_assertion_behaviors(mock_usage)

        assert isinstance(assertion_mapping, dict)
        assert "verify(mock).method()" in assertion_mapping
        assert (
            assertion_mapping["verify(mock).method()"]
            == "assert mock.method.call_args_list.count(call()) == 1"
        )
        assert "when(mock.method()).thenReturn(value)" in assertion_mapping

    def test_setup_keeps_strings(self) -> None:
        """Test that the contents of a string are not code."""
        assert (
            self.generator._map_setup_behavior(
                'when(s.name()).thenReturn("brand new item (Mockito.any)");'
            )
            == 's.name.return_value = "brand new item (Mockito.any)";'
        )

    def test_setup_with_consecutive_values(self) -> None:
        """Test that each call gets its value, not all of them."""
        assert (
            self.generator._map_setup_behavior("when(s.next()).thenReturn(1, f(2, 3));")
            == "s.next.side_effect = [1, f(2, 3)];"
        )

    def test_setup_for_certain_arguments_stays_unconverted(self) -> None:
        """Test that no stub or check loses its arguments or later behaviors."""
        for setup in (
            "when(s.get(1)).thenReturn(a);",
            "when(s.get()).thenReturn(a).thenReturn(b);",
            "verify(s).go(any());",
            "verify(s).go(eq(1), anyString());",
            "verify(s).go(ArgumentMatchers.<User>any());",
            "verify(s).go((List<User>) any());",
            "verify(s).go(org.mockito.ArgumentMatchers.any());",
            "verify(s).go(/* id */ any());",
            "verify(s, times(2)).go(captor.capture());",
            "verify(s).go(1, this.captor.capture());",
            "verify(s, never()).go(1);",
            "inOrder.verify(s).go(1);",
        ):
            assert self.generator._map_setup_behavior(setup) == setup
        assert (
            self.generator._map_setup_behavior("when(s.get(anyInt())).thenReturn(a);")
            == "s.get.return_value = a;"
        )
        assert (
            self.generator._map_setup_behavior("verify(s, times(2)).go();")
            == "assert s.go.call_args_list.count(call()) == 2;"
        )

    def test_numbers_and_classes_in_a_setup(self) -> None:
        """Test literals that Python does not have."""
        assert (
            self.generator._map_setup_behavior("verify(s).go(1L, User.class); // 1L")
            == "assert s.go.call_args_list.count(call(1, User)) == 1; # 1L"
        )

    def test_verify_counts_the_calls_with_its_arguments(self) -> None:
        """Test that the checks pass and fail as in Mockito."""
        imports = self.generator._generate_imports(
            MockUsage(mock_type="brobot_programmatic_mock", mock_class="BrobotMock")
        )
        checks = self.generator._map_setup_behavior(
            'Mockito.verify(m).go(1); org.mockito.Mockito.verify(m).go("a(b", f(2, 3));'
            "verify(m, times(2)).go(4); verify(m, times(0)).go(5);"
        )

        def check(*calls: tuple[Any, ...]) -> None:
            mock = Mock()
            for arguments in calls:
                mock.go(*arguments)
            exec(f"{imports}\n{checks}", {"m": mock, "f": lambda a, b: a + b})

        correct: list[tuple[Any, ...]] = [(1,), ("a(b", 5), (4,), (4,), (7,)]
        check(*correct)
        for wrong in (correct[1:], [*correct, (1,)], correct[:3], [*correct, (5,)]):
            with pytest.raises(AssertionError):
                check(*wrong)

    @pytest.mark.parametrize(
        "mock_type",
        [
            "brobot_annotation_mock",
            "brobot_programmatic_mock",
            "brobot_state_mock",
            "brobot_gui_model",
            "brobot_test_environment",
            "some_other_mock",
        ],
    )
    def test_generated_mock_code_runs(self, mock_type: str) -> None:
        mock_usage = MockUsage(
            mock_type=mock_type,
            mock_class="BrobotMock",
            configuration={"elements": {"button": {}}, "actions": ["click"]},
        )

        if mock_type in ["brobot_state_mock", "brobot_gui_model", "brobot_test_environment"]:
            pytest.importorskip("qontinui")

        code = self.generator.create_equivalent_mock(mock_usage)
        namespace: dict[str, Any] = {}
        exec(code, namespace)

        if mock_type == "brobot_state_mock":
            assert namespace["state_mock"].element("button").click().success
        if mock_type == "brobot_gui_model":
            model = namespace["gui_model_mock"]
            assert model.simulate_interaction("button", "click").success
            assert not model.simulate_interaction("missing", "click").success

        if mock_type == "brobot_annotation_mock":
            assert fixture_body(namespace["mock_object"])().is_active()
        if mock_type == "brobot_test_environment":
            env = next(fixture_body(namespace["qontinui_test_environment"])())
            assert env.gui_simulator.simulate_action().success

    def test_generated_state_simulation_runs(self) -> None:
        pytest.importorskip("qontinui")
        model = GuiModel(model_name="Login", elements={"button": {}}, actions=["click"])
        namespace: dict[str, Any] = {}

        exec(self.generator.preserve_state_simulation(model), namespace)

        assert namespace["button_mock"].click().success
        assert namespace["action_simulator"].simulate_action("click").success

    def test_generated_integration_setup_runs(self) -> None:
        pytest.importorskip("qontinui")
        usage = MockUsage(mock_type="brobot_state_mock", mock_class="StateObject")
        namespace: dict[str, Any] = {}

        exec(self.generator.generate_integration_test_setup([usage]), namespace)

        env = next(fixture_body(namespace["integrated_mock_environment"])())
        assert env.get_mock("mock_0_stateobject") is not None
        assert env.simulate_workflow([{"action_name": "click"}])


def fixture_body(fixture: Any) -> Any:
    """The function a generated pytest fixture decorates."""
    wrapped = getattr(fixture, "__pytest_wrapped__", None)
    return wrapped.obj if wrapped else inspect.unwrap(fixture)
