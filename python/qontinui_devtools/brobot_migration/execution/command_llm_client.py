"""
LLM client that runs a command of the user.
"""

import logging
import os
import shlex
import shutil
import tempfile

from qontinui.ai_providers import AnalysisRequest, CustomCommandProvider

TIMEOUT_SECONDS = 600


class CommandLLMClient:
    """Gets each completion from the output of a command."""

    def __init__(self, template: str) -> None:
        """
        Check the command, without running it.

        Args:
            template: Command in which {prompt} stands for the prompt

        Raises:
            ValueError: If the command cannot be run
        """
        try:
            words = shlex.split(template)
        except ValueError as e:
            raise ValueError(f"The LLM command cannot be split: {e}") from e
        if not any("{prompt}" in word for word in words):
            raise ValueError("The LLM command does not contain {prompt}")
        program = shutil.which(words[0])
        if program is None:
            raise ValueError(f"The program of the LLM command was not found: {words[0]}")

        # A relative path would not be found from the temporary directory
        words[0] = os.path.abspath(program)
        self._provider = CustomCommandProvider(shlex.join(words), shell=False)

        # complete() raises the error. The provider would also log it with a
        # traceback, and at the debug level the command with what it contains
        logging.getLogger(CustomCommandProvider.__module__).setLevel(logging.CRITICAL)

    def complete(self, prompt: str) -> str:
        """
        Run the command in an empty directory and return its output.

        Raises:
            RuntimeError: If the command fails
        """
        with tempfile.TemporaryDirectory() as directory:
            result = self._provider.analyze(
                AnalysisRequest(
                    prompt=prompt,
                    working_directory=directory,
                    timeout_seconds=TIMEOUT_SECONDS,
                )
            )
        if not result.success:
            raise RuntimeError(result.error.strip())
        if "\ufffd" in result.output:
            raise RuntimeError(
                "the output of the command holds U+FFFD, so it is probably not in "
                "the system's encoding"
            )
        return result.output
