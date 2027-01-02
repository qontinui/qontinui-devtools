"""
Integration test environment setup for Python migration.

This module handles the setup of Python integration test environments,
including component wiring, dependency injection, database mocking,
and external service mocking patterns.
"""

import keyword
import re
import textwrap
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ..core.models import TestFile
from ..core.python_names import camel_to_snake, python_class_name
from ..core.skipped_tests import skipped_tests
from ..core.unique_names import unique_names

# Fixtures that the generated code or pytest defines, and the parameter before them
_RESERVED_FIXTURES = [
    "database_connection",
    "database_container",
    "database_mock",
    "integration_environment",
    "multi_component_scenario",
    "request",
    "self",
]


def _fixture_name(name: str) -> str:
    """Convert a Java class name or a service name to a Python identifier."""
    name = re.sub(r"\W+", "_", camel_to_snake(re.sub(r"^\W+|\W+$", "", name)))
    if not name or name[0].isdigit():
        name = f"component_{name}".rstrip("_")
    return f"{name}_component" if keyword.iskeyword(name) else name


def _defined_names(fixtures: list[str]) -> list[str]:
    """Get the names of the functions in lines of code that are not indented."""
    return re.findall(r"^def (\w+)\(", "\n".join(fixtures), re.MULTILINE)


@dataclass
class ComponentConfiguration:
    """Configuration for a component in the integration test environment."""

    component_name: str
    component_type: str
    dependencies: list[str] = field(default_factory=list)
    mock_type: str | None = None  # 'mock', 'spy', 'real'
    configuration: dict[str, Any] = field(default_factory=dict)


@dataclass
class DatabaseConfiguration:
    """Configuration for database setup in integration tests."""

    database_type: str = "in_memory"  # 'in_memory', 'testcontainer', 'mock'
    connection_url: str | None = None
    schema_files: list[str] = field(default_factory=list)
    data_files: list[str] = field(default_factory=list)
    cleanup_strategy: str = "rollback"  # 'rollback', 'truncate', 'recreate'


@dataclass
class ExternalServiceConfiguration:
    """Configuration for external service mocking."""

    service_name: str
    service_type: str  # 'rest_api', 'message_queue', 'file_system', 'cache'
    mock_strategy: str = "mock"  # 'mock', 'wiremock', 'testcontainer'
    endpoints: list[str] = field(default_factory=list)
    mock_responses: dict[str, Any] = field(default_factory=dict)


class IntegrationTestEnvironment:
    """
    Manages the setup and configuration of Python integration test environments.

    Provides functionality to:
    - Set up component wiring for dependency injection
    - Configure database connections and test data
    - Mock external services and APIs
    - Manage test isolation and cleanup
    """

    def __init__(self) -> None:
        """Initialize the integration test environment."""
        self._components: dict[str, ComponentConfiguration] = {}
        self._database_config: DatabaseConfiguration | None = None
        self._external_services: dict[str, ExternalServiceConfiguration] = {}
        self._environment_variables: dict[str, str] = {}
        self._test_fixtures: list[str] = []
        self._cleanup_handlers: list[Callable[[], None]] = []

    def configure_component_wiring(self, test_file: TestFile) -> dict[str, list[str]]:
        """
        Configure component wiring for Python dependency injection.

        The fixtures are methods of a test class; the component registry is a class
        beside it.

        Args:
            test_file: The test file requiring component wiring

        Returns:
            Dictionary with wiring configuration and setup code
        """
        wiring_config: dict[str, Any] = {
            "imports": [],
            "fixtures": [],
            "setup_methods": [],
            "component_registry": [],
        }

        # Add basic dependency injection imports
        wiring_config["imports"].extend(
            [
                "import pytest",
                "from unittest.mock import Mock, MagicMock, patch",
                "from typing import Dict, Any, Optional",
            ]
        )

        # Extract components from test file
        components = self._extract_components_from_test_file(test_file)

        # Generate component registry
        wiring_config["component_registry"].extend(
            [
                "class ComponentRegistry:",
                '    """Registry for managing test components and their dependencies."""',
                "    ",
                "    def __init__(self) -> None:",
                "        self._components = {}",
                "        self._mocks = {}",
                "    ",
                "    def register_component(self, name: str, component: Any, is_mock: bool = False):",
                '        """Register a component in the registry."""',
                "        if is_mock:",
                "            self._mocks[name] = component",
                "        else:",
                "            self._components[name] = component",
                "    ",
                "    def get_component(self, name: str) -> Any:",
                '        """Get a component from the registry."""',
                "        if name in self._mocks:",
                "            return self._mocks[name]",
                "        return self._components.get(name)",
                "    ",
                "    def wire_dependencies(self, component: Any, dependencies: Dict[str, str]):",
                '        """Wire dependencies into a component."""',
                "        for attr_name, dep_name in dependencies.items():",
                "            dependency = self.get_component(dep_name)",
                "            if dependency:",
                "                setattr(component, attr_name, dependency)",
            ]
        )

        # Generate component fixtures
        for component in components:
            fixture_code = self._generate_component_fixture(component)
            wiring_config["fixtures"].extend(fixture_code)
            wiring_config["fixtures"].append("")

        # Generate main integration test fixture
        names = [component.component_name for component in components]
        wiring_config["fixtures"].extend(
            [
                "@pytest.fixture",
                f"def integration_environment({', '.join(['self', *names])}):",
                '    """Set up the integration test environment."""',
                "    registry = ComponentRegistry()",
                *(
                    f"    registry.register_component({component.component_name!r}, "
                    f"{component.component_name}, is_mock={component.mock_type == 'mock'})"
                    for component in components
                ),
                "    return registry",
            ]
        )

        return wiring_config

    def configure_database_environment(
        self, database_config: DatabaseConfiguration
    ) -> list[str]:
        """
        Configure database environment for integration tests.

        Args:
            database_config: Database configuration settings

        Returns:
            List of Python code lines: a fixture for a test class
        """
        self._database_config = database_config

        setup_code: list[Any] = []

        if database_config.database_type == "in_memory":
            setup_code.extend(self._setup_in_memory_database(database_config))
        elif database_config.database_type == "testcontainer":
            setup_code.extend(self._setup_testcontainer_database(database_config))
        elif database_config.database_type == "mock":
            setup_code.extend(self._setup_mock_database(database_config))

        return setup_code

    def configure_external_service_mocking(
        self,
        services: list[ExternalServiceConfiguration],
        used_names: Iterable[str] = (),
    ) -> list[str]:
        """
        Configure external service mocking patterns.

        Args:
            services: List of external service configurations
            used_names: Names of the other fixtures of the test class

        Returns:
            List of Python code lines: a fixture for a test class for each service
        """
        setup_code: list[Any] = []
        reserved = {*_RESERVED_FIXTURES, *used_names}
        fixture_names = unique_names(
            [
                *reserved,
                *(f"{_fixture_name(service.service_name)}_mock" for service in services),
            ]
        )[len(reserved) :]

        for service, name in zip(services, fixture_names, strict=True):
            self._external_services[service.service_name] = service

            if service.service_type == "rest_api":
                setup_code.extend(self._setup_rest_api_mock(service, name))
            elif service.service_type == "message_queue":
                setup_code.extend(self._setup_message_queue_mock(service, name))
            elif service.service_type == "file_system":
                setup_code.extend(self._setup_file_system_mock(service, name))
            elif service.service_type == "cache":
                setup_code.extend(self._setup_cache_mock(service, name))
            setup_code.append("")

        return setup_code

    def create_multi_component_test_scenario(
        self, test_file: TestFile
    ) -> dict[str, list[str]]:
        """
        Create the fixture and the helper class of multi-component scenarios.

        Args:
            test_file: The test file with multi-component tests

        Returns:
            Dictionary with test scenario setup code
        """
        scenario_config: dict[str, Any] = {
            "imports": [],
            "fixtures": [],
            "helper_methods": [],
        }

        # Add imports for multi-component testing
        scenario_config["imports"].extend(
            [
                "import pytest",
                "import asyncio",
                "from unittest.mock import Mock, patch, call",
                "from typing import List, Dict, Any",
            ]
        )

        # Generate scenario fixtures
        scenario_config["fixtures"].extend(
            [
                "@pytest.fixture(scope='function')",
                "def multi_component_scenario(self, integration_environment):",
                '    """Set up a multi-component test scenario."""',
                "    scenario = MultiComponentScenario(integration_environment)",
                "    scenario.setup()",
                "    yield scenario",
                "    scenario.cleanup()",
            ]
        )

        # Generate scenario helper class
        scenario_config["helper_methods"].extend(
            [
                "class MultiComponentScenario:",
                '    """Helper class for managing multi-component test scenarios."""',
                "    ",
                "    def __init__(self, environment) -> None:",
                "        self.environment = environment",
                "        self.interactions = []",
                "        self.state_snapshots = {}",
                "    ",
                "    def setup(self):",
                '        """Set up the scenario."""',
                "        # Initialize component interactions",
                "        pass",
                "    ",
                "    def record_interaction(self, component: str, method: str, args: tuple, result: Any):",
                '        """Record a component interaction for verification."""',
                "        self.interactions.append({",
                "            'component': component,",
                "            'method': method,",
                "            'args': args,",
                "            'result': result",
                "        })",
                "    ",
                "    def verify_interaction_sequence(self, expected_sequence: List[Dict]):",
                '        """Verify that interactions occurred in the expected sequence."""',
                "        assert len(self.interactions) == len(expected_sequence)",
                "        for actual, expected in zip(self.interactions, expected_sequence):",
                "            assert actual['component'] == expected['component']",
                "            assert actual['method'] == expected['method']",
                "    ",
                "    def cleanup(self):",
                '        """Clean up the scenario."""',
                "        self.interactions.clear()",
                "        self.state_snapshots.clear()",
            ]
        )

        return scenario_config

    def _extract_components_from_test_file(
        self, test_file: TestFile
    ) -> list[ComponentConfiguration]:
        """Extract component configurations from test file."""
        components: list[Any] = []

        # Extract from mock usage
        for mock_usage in test_file.mock_usage:
            if mock_usage.mock_type in ["spring_mock", "autowired"]:
                component = ComponentConfiguration(
                    component_name=_fixture_name(mock_usage.mock_class),
                    component_type=mock_usage.mock_class,
                    mock_type=(
                        "mock" if mock_usage.mock_type == "spring_mock" else "real"
                    ),
                )
                components.append(component)

        names = unique_names(
            [*_RESERVED_FIXTURES, *(c.component_name for c in components)]
        )[len(_RESERVED_FIXTURES) :]
        for component, name in zip(components, names, strict=True):
            component.component_name = name

        return components

    def _generate_component_fixture(
        self, component: ComponentConfiguration
    ) -> list[str]:
        """Generate pytest fixture for a component."""
        fixture_code: list[Any] = []

        if component.mock_type == "mock":
            fixture_code.extend(
                [
                    "@pytest.fixture",
                    f"def {component.component_name}(self):",
                    f'    """Mock {component.component_type} for testing."""',
                    f"    mock = Mock(name={component.component_type!r})",
                    "    # Configure mock behavior",
                    "    return mock",
                ]
            )
        else:
            fixture_code.extend(
                [
                    "@pytest.fixture",
                    f"def {component.component_name}(self):",
                    f'    """Real {component.component_type} instance for testing."""',
                    f"    pytest.skip('Not translated: return a {component.component_type}')",
                ]
            )

        return fixture_code

    def _setup_in_memory_database(self, config: DatabaseConfiguration) -> list[str]:
        """Set up in-memory database configuration."""
        return [
            "@pytest.fixture(scope='class')",
            "def database_connection(self):",
            '    """Set up in-memory database connection."""',
            "    import sqlite3",
            "    conn = sqlite3.connect(':memory:')",
            "    ",
            "    # Execute schema files",
            f"    schema_files = {[str(path) for path in config.schema_files]}",
            "    for schema_file in schema_files:",
            "        with open(schema_file, 'r') as f:",
            "            conn.executescript(f.read())",
            "    ",
            "    # Load test data",
            f"    data_files = {[str(path) for path in config.data_files]}",
            "    for data_file in data_files:",
            "        with open(data_file, 'r') as f:",
            "            conn.executescript(f.read())",
            "    ",
            "    yield conn",
            "    conn.close()",
        ]

    def _setup_testcontainer_database(self, config: DatabaseConfiguration) -> list[str]:
        """Set up testcontainer database configuration."""
        return [
            "@pytest.fixture(scope='class')",
            "def database_container(self):",
            '    """Set up database test container."""',
            "    import testcontainers.postgres",
            "",
            "    with testcontainers.postgres.PostgresContainer() as postgres:",
            "        connection_url = postgres.get_connection_url()",
            "        yield connection_url",
        ]

    def _setup_mock_database(self, config: DatabaseConfiguration) -> list[str]:
        """Set up mock database configuration."""
        return [
            "@pytest.fixture",
            "def database_mock(self):",
            '    """Set up database mock."""',
            "    mock_db = Mock()",
            "    # Configure mock database behavior",
            "    return mock_db",
        ]

    def _setup_rest_api_mock(
        self, service: ExternalServiceConfiguration, name: str
    ) -> list[str]:
        """Set up REST API mocking."""
        setup_code = [
            "@pytest.fixture",
            f"def {name}(self):",
            f'    """Mock {service.service_name} REST API."""',
            "    import requests_mock",
            "",
            "    with requests_mock.Mocker() as m:",
        ]

        # Add mock responses for each endpoint
        for endpoint in service.endpoints:
            if endpoint in service.mock_responses:
                response = service.mock_responses[endpoint]
                setup_code.append(f"        m.get({endpoint!r}, json={response!r})")

        setup_code.extend(["        yield m"])

        return setup_code

    def _setup_message_queue_mock(
        self, service: ExternalServiceConfiguration, name: str
    ) -> list[str]:
        """Set up message queue mocking."""
        return [
            "@pytest.fixture",
            f"def {name}(self):",
            f'    """Mock {service.service_name} message queue."""',
            "    mock_queue = Mock()",
            "    # Configure message queue mock behavior",
            "    return mock_queue",
        ]

    def _setup_file_system_mock(
        self, service: ExternalServiceConfiguration, name: str
    ) -> list[str]:
        """Set up file system mocking."""
        return [
            "@pytest.fixture",
            f"def {name}(self):",
            f'    """Mock {service.service_name} file system."""',
            "    with patch('builtins.open') as mock_open:",
            "        # Configure file system mock behavior",
            "        yield mock_open",
        ]

    def _setup_cache_mock(
        self, service: ExternalServiceConfiguration, name: str
    ) -> list[str]:
        """Set up cache mocking."""
        return [
            "@pytest.fixture",
            f"def {name}(self):",
            f'    """Mock {service.service_name} cache."""',
            "    mock_cache = Mock()",
            "    # Configure cache mock behavior",
            "    mock_cache.get.return_value = None",
            "    mock_cache.set.return_value = True",
            "    return mock_cache",
        ]


class IntegrationTestGenerator:
    """
    Generates complete integration test files with environment setup.
    """

    def __init__(self) -> None:
        """Initialize the integration test generator."""
        self.environment = IntegrationTestEnvironment()

    def generate_integration_test_file(
        self,
        test_file: TestFile,
        database_config: DatabaseConfiguration | None = None,
        external_services: list[ExternalServiceConfiguration] | None = None,
    ) -> str:
        """
        Generate a complete integration test file with environment setup.

        The Java tests are not translated: each becomes a skipped test that quotes its
        code. The fixtures are ready for the translation.

        Args:
            test_file: The original test file to migrate
            database_config: Database configuration for the test
            external_services: External service configurations

        Returns:
            Complete Python integration test file content
        """
        wiring = self.environment.configure_component_wiring(test_file)
        scenario = self.environment.create_multi_component_test_scenario(test_file)

        fixtures = [*wiring["fixtures"], "", *scenario["fixtures"], ""]
        if database_config:
            fixtures += self.environment.configure_database_environment(database_config)
            fixtures.append("")
        if external_services:
            fixtures += self.environment.configure_external_service_mocking(
                external_services, _defined_names(fixtures)
            )
        fixture_code = "\n".join(fixtures)

        lines = [
            '"""',
            # A backslash of a Windows path would be an escape sequence
            f"Integration tests migrated from {test_file.path.as_posix()}",
            '"""',
            "",
            "from typing import Any, Dict, List",
            "from unittest.mock import Mock, patch",
            "",
            "import pytest",
            "",
            "",
            *wiring["component_registry"],
            "",
            "",
            *scenario["helper_methods"],
            "",
            "",
            f"class {python_class_name(test_file.class_name)}:",
            f'    """Integration tests for {test_file.class_name}."""',
            "",
            textwrap.indent(fixture_code, "    "),
            skipped_tests(test_file, _defined_names(fixtures)),
        ]

        return "\n".join(lines)
