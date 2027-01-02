"""
Qontinui mock generator for creating equivalent Qontinui mocks from Brobot patterns.
"""

import re
from collections.abc import Callable
from typing import Any

from ..core.interfaces import MockGenerator
from ..core.java_literals import convert_comments, convert_java_literals
from ..core.models import GuiModel, MockUsage
from ..translation.assertion_converter import STRING_LITERAL, split_top_level

# Mockito calls that stand for a set of arguments, not for a value, and comments, which
# can hide one
_ARGUMENT_MATCHER = re.compile(
    r"(?:\([^()]*\)\s*)?(?:[\w.]*Matchers\s*\.\s*)?(?:<[^()]*>\s*)?"
    r"(?:any\w*|eq|same|refEq|isA|isNull|isNotNull|notNull|nullable|matches|contains"
    r"|startsWith|endsWith|\w+That|not|and|or|gt|geq|lt|leq|cmpEq|aryEq|find)\s*\("
    r"|.*(?:\.\s*capture\s*\(\s*\)|//|/\*)",
    re.DOTALL,
)


class QontinuiMockGenerator(MockGenerator):
    """
    Generates equivalent Qontinui mocks from Brobot mock usage patterns,
    preserving GUI state simulation and behavior mapping.
    """

    def __init__(self) -> None:
        """Initialize the Qontinui mock generator."""
        # Mapping from Brobot mock classes to Qontinui equivalents
        self.mock_class_mapping = {
            "BrobotMock": "QontinuiMock",
            "StateObject": "QontinuiState",
            "ActionMock": "QontinuiActionMock",
            "RegionMock": "QontinuiRegionMock",
            "ImageMock": "QontinuiImageMock",
            "MatchMock": "QontinuiMatchMock",
            "TransitionMock": "QontinuiTransitionMock",
            "BrobotTestMock": "QontinuiTestMock",
        }

        # Mapping from Brobot actions to Qontinui actions
        self.action_mapping = {
            "click": "click",
            "doubleClick": "double_click",
            "rightClick": "right_click",
            "type": "type_text",
            "getText": "get_text",
            "isVisible": "is_visible",
            "waitFor": "wait_for",
            "find": "find_element",
            "findAll": "find_all_elements",
            "hover": "hover",
            "drag": "drag",
            "drop": "drop",
            "scroll": "scroll",
        }

        # State simulation templates
        self.state_simulation_templates = {
            "basic_state": """
class MockState:
    def __init__(self, name: str) -> None:
        self.name = name
        self.elements: dict[Any, Any] = {}
        self.is_active = False

    def add_element(self, element_name: str, element_config: dict) -> None:
        self.elements[element_name] = element_config

    def get_element(self, element_name: str) -> Any:
        return self.elements.get(element_name)

    def activate(self) -> None:
        self.is_active = True

    def deactivate(self) -> None:
        self.is_active = False
""",
            "gui_simulation": """
class GuiSimulator:
    def __init__(self) -> None:
        self.states: dict[Any, Any] = {}
        self.current_state = None

    def add_state(self, state_name: str, state_config: dict) -> None:
        self.states[state_name] = state_config

    def transition_to(self, state_name: str) -> Any:
        if state_name in self.states:
            self.current_state = state_name
            return True
        return False

    def simulate_action(self, action_name: str, **kwargs) -> Any:
        # Simulate GUI action without actual GUI interaction
        return {"action": action_name, "result": "success", "kwargs": kwargs}
""",
        }

    def create_equivalent_mock(self, mock_usage: MockUsage) -> str:
        """
        Create equivalent Qontinui mock code from Brobot mock usage.

        Args:
            mock_usage: The Brobot mock usage to convert

        Returns:
            Python code string for equivalent Qontinui mock
        """
        mock_code_parts: list[Any] = []

        # Add imports
        mock_code_parts.append(self._generate_imports(mock_usage))

        # Generate mock based on type
        if mock_usage.mock_type == "brobot_annotation_mock":
            mock_code_parts.append(self._generate_annotation_mock(mock_usage))
        elif mock_usage.mock_type == "brobot_programmatic_mock":
            mock_code_parts.append(self._generate_programmatic_mock(mock_usage))
        elif mock_usage.mock_type == "brobot_state_mock":
            mock_code_parts.append(self._generate_state_mock(mock_usage))
        elif mock_usage.mock_type == "brobot_gui_model":
            mock_code_parts.append(self._generate_gui_model_mock(mock_usage))
        elif mock_usage.mock_type == "brobot_test_environment":
            mock_code_parts.append(self._generate_test_environment_mock(mock_usage))
        else:
            mock_code_parts.append(self._generate_generic_mock(mock_usage))

        return "\n\n".join(filter(None, mock_code_parts))

    def preserve_state_simulation(self, gui_model: GuiModel) -> str:
        """
        Generate code to preserve GUI state simulation capabilities.

        Args:
            gui_model: The GUI model to preserve

        Returns:
            Python code for state simulation
        """
        simulation_code_parts: list[Any] = []

        simulation_code_parts.append(
            "from typing import Any\nfrom unittest.mock import Mock\n"
            "from qontinui.state_management.models import Element"
        )

        # Add state simulation class
        simulation_code_parts.append(self.state_simulation_templates["basic_state"])
        simulation_code_parts.append(self.state_simulation_templates["gui_simulation"])

        # Generate specific state setup
        state_setup = self._generate_state_setup(gui_model)
        simulation_code_parts.append(state_setup)

        # Generate element mocks
        element_mocks = self._generate_element_mocks(gui_model)
        simulation_code_parts.append(element_mocks)

        # Generate action simulation
        action_simulation = self._generate_action_simulation(gui_model)
        simulation_code_parts.append(action_simulation)

        return "\n\n".join(filter(None, simulation_code_parts))

    def _generate_imports(self, mock_usage: MockUsage) -> str:
        """Generate necessary import statements."""
        imports = [
            "from typing import Any",
            "from unittest.mock import Mock, MagicMock, call, patch",
        ]
        mock_type = mock_usage.mock_type

        if mock_type in ["brobot_annotation_mock", "brobot_test_environment"]:
            imports.append("import pytest")

        if mock_type in ["brobot_state_mock", "brobot_gui_model"]:
            imports.append("from qontinui.state_management.models import Element, State")

        if mock_type == "brobot_test_environment":
            imports.append(
                "from qontinui.persistence.state_manager import StateManager"
            )

        return "\n".join(imports)

    def _generate_annotation_mock(self, mock_usage: MockUsage) -> str:
        """Generate mock from annotation-based Brobot mock."""
        qontinui_class = self.mock_class_mapping.get(
            mock_usage.mock_class, "QontinuiMock"
        )
        field_name = mock_usage.configuration.get("field_name", "mock_object")

        return f"""
# Equivalent Qontinui mock for {mock_usage.mock_class}
@pytest.fixture
def {field_name}():
    mock = Mock(name="{qontinui_class}")
    # Configure mock behavior to match Brobot patterns
    mock.is_active = Mock(return_value=True)
    mock.get_elements = Mock(return_value=[])
    return mock"""

    def _generate_programmatic_mock(self, mock_usage: MockUsage) -> str:
        """Generate programmatic mock creation."""
        qontinui_class = self.mock_class_mapping.get(
            mock_usage.mock_class, "QontinuiMock"
        )
        variable_name = mock_usage.configuration.get("variable_name", "mock_object")

        return f"""
# Programmatic Qontinui mock for {mock_usage.mock_class}
{variable_name} = Mock(name="{qontinui_class}")
{variable_name}.configure_mock(**{{
    'is_active.return_value': True,
    'get_elements.return_value': [],
    'perform_action.return_value': Mock(success=True)
}})"""

    def _generate_state_mock(self, mock_usage: MockUsage) -> str:
        """Generate state object mock."""
        variable_name = mock_usage.configuration.get("variable_name", "state_mock")

        mock_code = f"""
# Qontinui State mock with GUI simulation
{variable_name} = Mock(spec=State)
{variable_name}.name = "mock_state"
{variable_name}.is_active = True
{variable_name}.elements = {{}}

# Mock element access
def mock_get_element(element_name) -> Any:
    if element_name not in {variable_name}.elements:
        element_mock = Mock(spec=Element)
        element_mock.name = element_name
        element_mock.is_visible = Mock(return_value=True)
        element_mock.click = Mock(return_value=Mock(success=True))
        {variable_name}.elements[element_name] = element_mock
    return {variable_name}.elements[element_name]

{variable_name}.get_element = mock_get_element
{variable_name}.element = mock_get_element  # Alias for Brobot compatibility"""

        return mock_code

    def _generate_gui_model_mock(self, mock_usage: MockUsage) -> str:
        """Generate GUI model mock."""
        elements = mock_usage.configuration.get("elements", {})
        actions = mock_usage.configuration.get("actions", [])

        mock_code = """
# GUI Model Mock with element and action simulation
class GuiModelMock:
    def __init__(self) -> None:
        self.elements: dict[Any, Any] = {}
        self.actions: dict[Any, Any] = {}
        self.state_properties: dict[Any, Any] = {}

    def add_element(self, name, config) -> Any:
        element_mock = Mock(spec=Element)
        element_mock.name = name
        element_mock.config = config
        element_mock.is_visible = Mock(return_value=True)
        self.elements[name] = element_mock
        return element_mock

    def add_action(self, name, behavior=None) -> Any:
        action_mock = Mock()
        if behavior:
            action_mock.side_effect = behavior
        else:
            action_mock.return_value = Mock(success=True)
        self.actions[name] = action_mock
        return action_mock

    def simulate_interaction(self, element_name, action_name, **kwargs) -> Any:
        element = self.elements.get(element_name)
        action = self.actions.get(action_name)
        if element and action:
            return action(**kwargs)
        return Mock(success=False, error="Element or action not found")

gui_model_mock = GuiModelMock()"""

        # Add specific elements and actions
        for element_name, element_config in elements.items():
            mock_code += (
                f"\ngui_model_mock.add_element('{element_name}', {element_config})"
            )

        for action_name in actions:
            qontinui_action = self.action_mapping.get(action_name, action_name)
            mock_code += f"\ngui_model_mock.add_action('{qontinui_action}')"

        return mock_code

    def _generate_test_environment_mock(self, mock_usage: MockUsage) -> str:
        """Generate test environment mock."""
        return """
# Qontinui Test Environment Mock
@pytest.fixture(scope="class")
def qontinui_test_environment() -> Any:
    \"\"\"Mock test environment that simulates Brobot's @BrobotTest functionality.\"\"\"

    class QontinuiTestEnvironment:
        def __init__(self) -> None:
            self.state_manager = Mock(spec=StateManager)
            self.gui_simulator = Mock()
            self.action_executor = Mock()

        def setup_gui_simulation(self) -> None:
            \"\"\"Setup GUI simulation without actual GUI components.\"\"\"
            self.gui_simulator.is_active = True
            self.gui_simulator.simulate_action = Mock(return_value=Mock(success=True))

        def cleanup(self) -> None:
            \"\"\"Cleanup test environment.\"\"\"
            self.gui_simulator.is_active = False

    env = QontinuiTestEnvironment()
    env.setup_gui_simulation()
    yield env
    env.cleanup()"""

    def _generate_generic_mock(self, mock_usage: MockUsage) -> str:
        """Generate generic mock for unknown types."""
        qontinui_class = self.mock_class_mapping.get(
            mock_usage.mock_class, "QontinuiMock"
        )

        return f"""
# Generic Qontinui mock for {mock_usage.mock_class}
mock_object = Mock(name="{qontinui_class}")
mock_object.configure_mock(**{{
    'is_active.return_value': True,
    'perform_action.return_value': Mock(success=True)
}})"""

    def _generate_state_setup(self, gui_model: GuiModel) -> str:
        """Generate state setup code."""
        setup_code = f"""
# State setup for {gui_model.model_name}
mock_state = MockState("{gui_model.model_name}")"""

        # Add elements to state
        for element_name, element_config in gui_model.elements.items():
            setup_code += (
                f"\nmock_state.add_element('{element_name}', {element_config})"
            )

        # Set state properties
        for prop_name, prop_value in gui_model.state_properties.items():
            setup_code += f"\nmock_state.{prop_name} = {prop_value}"

        return setup_code

    def _generate_element_mocks(self, gui_model: GuiModel) -> str:
        """Generate element mocks."""
        if not gui_model.elements:
            return ""

        element_code = "# Element mocks"

        for element_name, element_config in gui_model.elements.items():
            element_code += f"""

{element_name}_mock = Mock(spec=Element)
{element_name}_mock.name = "{element_name}"
{element_name}_mock.config = {element_config}
{element_name}_mock.is_visible = Mock(return_value=True)
{element_name}_mock.get_bounds = Mock(return_value=(0, 0, 100, 50))"""

            # Add action methods to element
            for action in gui_model.actions:
                qontinui_action = self.action_mapping.get(action, action)
                element_code += f"\n{element_name}_mock.{qontinui_action} = Mock(return_value=Mock(success=True))"

        return element_code

    def _generate_action_simulation(self, gui_model: GuiModel) -> str:
        """Generate action simulation code."""
        if not gui_model.actions:
            return ""

        action_code = """
# Action simulation
class ActionSimulator:
    def __init__(self) -> None:
        self.action_history: list[Any] = []

    def simulate_action(self, action_name, element_name=None, **kwargs) -> Any:
        qontinui_action = self._map_action(action_name)
        result = Mock(
            success=True,
            action=qontinui_action,
            element=element_name,
            **kwargs
        )
        self.action_history.append(result)
        return result

    def _map_action(self, brobot_action) -> Any:
        action_mapping = {"""

        # Add action mappings
        for action in gui_model.actions:
            qontinui_action = self.action_mapping.get(action, action)
            action_code += f"\n            '{action}': '{qontinui_action}',"

        action_code += """
        }
        return action_mapping.get(brobot_action, brobot_action)

    def get_action_history(self) -> Any:
        return self.action_history.copy()

    def clear_history(self) -> Any:
        self.action_history.clear()

action_simulator = ActionSimulator()"""

        return action_code

    def create_mock_behavior_mapping(
        self, brobot_mock: MockUsage, qontinui_mock_code: str
    ) -> dict[str, str | dict[str, str]]:
        """
        Create behavior mapping from Brobot to Qontinui mock patterns.

        Args:
            brobot_mock: Original Brobot mock usage
            qontinui_mock_code: Generated Qontinui mock code

        Returns:
            Dictionary mapping Brobot behaviors to Qontinui equivalents
        """
        behavior_mapping: dict[str, str | dict[str, str]] = {}

        # Map mock setup patterns
        if "setup_code" in brobot_mock.configuration:
            setup_code = brobot_mock.configuration["setup_code"]
            behavior_mapping["setup"] = self._map_setup_behavior(setup_code)

        # Map action patterns
        if brobot_mock.mock_type in ["brobot_state_mock", "brobot_gui_model"]:
            behavior_mapping["actions"] = self._map_action_behaviors(brobot_mock)

        # Map assertion patterns
        behavior_mapping["assertions"] = self._map_assertion_behaviors(brobot_mock)

        return behavior_mapping

    def _map_setup_behavior(self, setup_code: str) -> str:
        """Map Brobot setup code to Qontinui equivalent."""
        # Patterns must not see what a string contains
        strings: list[str] = []

        def hide_string(match: re.Match[str]) -> str:
            strings.append(match.group())
            return f"__string_{len(strings) - 1}__"

        def set_behavior(attribute: str) -> Callable[[re.Match[str]], str]:
            def replace(match: re.Match[str]) -> str:
                values, _ = split_top_level(match.group(2), ",")
                if len(values) == 1:
                    return f"{match.group(1)}.{attribute} = {values[0]}"
                # Mockito gives one value per call
                return f"{match.group(1)}.side_effect = [{', '.join(values)}]"

            return replace

        def count_calls(match: re.Match[str]) -> str:
            mock, times, method, arguments = match.groups()
            values, _ = split_top_level(arguments, ",")
            if any(_ARGUMENT_MATCHER.match(value) for value in values):
                return match.group()
            # Mockito ignores the calls with other arguments
            calls = f"{mock}.{method}.call_args_list.count(call({arguments}))"
            return f"assert {calls} == {times or 1}"

        # The text between balanced parentheses, one level of nesting deep
        args = r"([^()]*(?:\([^()]*\)[^()]*)*)"
        # A Python mock has one behavior for all arguments, so a stub for certain
        # arguments stays unconverted, as does a chain of several behaviors
        when = r"\bwhen\(\s*([\w.]+)\((?:\s*any\w*\(\)\s*,?)*\s*\)\s*\)"
        replacements: list[tuple[str, str | Callable[[re.Match[str]], str]]] = [
            (r"\b(?:org\.mockito\.)?Mockito\.", ""),
            (r"\bnew\s+(?=\w)", ""),
            (r"\bmock\(\s*(\w+)\.class\s*\)", r"Mock(spec=\1)"),
            (
                rf"{when}\s*\.thenReturn\({args}\)(?!\s*\.)",
                set_behavior("return_value"),
            ),
            (
                rf"{when}\s*\.thenThrow\({args}\)(?!\s*\.)",
                set_behavior("side_effect"),
            ),
            (
                r"(?<![\w.])verify\(\s*(\w+)\s*(?:,\s*times\(\s*(\w+)\s*\)\s*)?\)"
                rf"\s*\.(\w+)\({args}\)",
                count_calls,
            ),
        ]

        qontinui_setup = re.sub(STRING_LITERAL, hide_string, setup_code)
        for brobot_pattern, replacement in replacements:
            qontinui_setup = re.sub(brobot_pattern, replacement, qontinui_setup)

        return re.sub(
            r"__string_(\d+)__",
            lambda match: strings[int(match.group(1))],
            convert_java_literals(convert_comments(qontinui_setup)),
        )

    def _map_action_behaviors(self, mock_usage: MockUsage) -> dict[str, str]:
        """Map Brobot action behaviors to Qontinui equivalents."""
        action_behaviors: dict[Any, Any] = {}

        # Map actions from configuration
        if "actions" in mock_usage.configuration:
            for action in mock_usage.configuration["actions"]:
                qontinui_action = self.action_mapping.get(action, action)
                action_behaviors[action] = qontinui_action

        return action_behaviors

    def _map_assertion_behaviors(self, mock_usage: MockUsage) -> dict[str, str]:
        """Map Brobot assertion patterns to Qontinui equivalents."""
        assertion_mapping = {
            "verify(mock).method()": "assert mock.method.call_args_list.count(call()) == 1",
            "verify(mock, times(n)).method()": "assert mock.method.call_args_list.count(call()) == n",
            "verifyNoMoreInteractions(mock)": "assert len(mock.mock_calls) == expected_call_count",
            "when(mock.method()).thenReturn(value)": "mock.method.return_value = value",
            "when(mock.method()).thenThrow(exception)": "mock.method.side_effect = exception",
        }

        return assertion_mapping

    def get_qontinui_mock_classes(self) -> dict[str, str]:
        """Get mapping of Brobot to Qontinui mock classes."""
        return self.mock_class_mapping.copy()

    def get_action_mappings(self) -> dict[str, str]:
        """Get mapping of Brobot to Qontinui actions."""
        return self.action_mapping.copy()

    def generate_integration_test_setup(self, mock_usages: list[MockUsage]) -> str:
        """
        Generate integration test setup code for multiple mocks.

        Args:
            mock_usages: List of mock usages to integrate

        Returns:
            Python code for integration test setup
        """
        imports = """from typing import Any
from unittest.mock import Mock

import pytest
from qontinui.persistence.state_manager import StateManager
"""

        setup_code = """
# Integration test setup with multiple Qontinui mocks
@pytest.fixture(scope="function")
def integrated_mock_environment() -> Any:
    \"\"\"Setup integrated mock environment for complex test scenarios.\"\"\"

    class IntegratedMockEnvironment:
        def __init__(self) -> None:
            self.mocks: dict[Any, Any] = {}
            self.state_manager = Mock(spec=StateManager)
            self.gui_simulator = GuiSimulator()

        def add_mock(self, name, mock_obj) -> None:
            self.mocks[name] = mock_obj

        def get_mock(self, name) -> Any:
            return self.mocks.get(name)

        def simulate_workflow(self, steps) -> Any:
            results: list[Any] = []
            for step in steps:
                result = self.gui_simulator.simulate_action(**step)
                results.append(result)
            return results

    env = IntegratedMockEnvironment()"""

        # Add individual mocks to the environment
        for i, mock_usage in enumerate(mock_usages):
            mock_name = f"mock_{i}_{mock_usage.mock_class.lower()}"
            qontinui_class = self.mock_class_mapping.get(
                mock_usage.mock_class, "QontinuiMock"
            )

            setup_code += f"""

    # Add {mock_usage.mock_class} mock
    {mock_name} = Mock(name="{qontinui_class}")
    env.add_mock('{mock_name}', {mock_name})"""

        setup_code += """

    yield env
    # Cleanup if needed"""

        return "\n".join(
            [imports, self.state_simulation_templates["gui_simulation"], setup_code]
        )
