import re
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DOCKER_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
ENV_EXAMPLE_PATH = REPO_ROOT / ".env.example"

FAST_PATH_REQUIRED_TOOLS = {
    "app_launch",
    "window_wait",
    "active_window_read",
}


def parse_csv(raw: str) -> set[str]:
    return {item.strip().lower() for item in str(raw or "").split(",") if item.strip()}


def extract_compose_default(text: str, key: str) -> str:
    pattern = rf"{re.escape(key)}:\s*\$\{{{re.escape(key)}:-([^}}]+)\}}"
    match = re.search(pattern, text)
    if not match:
        raise AssertionError(f"Missing docker-compose default for {key}")
    return match.group(1).strip()


def extract_env_assignment(text: str, key: str) -> str:
    pattern = rf"^{re.escape(key)}=(.+)$"
    match = re.search(pattern, text, flags=re.MULTILINE)
    if not match:
        raise AssertionError(f"Missing .env.example assignment for {key}")
    return match.group(1).strip()


class DesktopDefaultConfigTests(unittest.TestCase):
    def test_docker_compose_defaults_enable_host_control(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        enabled_default = extract_compose_default(compose_text, "OPENFIST_HOST_CONTROL_ENABLED")
        self.assertEqual(enabled_default.lower(), "true")

    def test_docker_compose_runner_defaults_include_desktop_fast_path_tools(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        allowed_host_tools = parse_csv(extract_compose_default(compose_text, "OPENFIST_ALLOWED_HOST_TOOLS"))
        self.assertTrue(
            FAST_PATH_REQUIRED_TOOLS.issubset(allowed_host_tools),
            f"docker-compose runner defaults missing fast-path tools: {sorted(FAST_PATH_REQUIRED_TOOLS - allowed_host_tools)}",
        )

    def test_docker_compose_agent_defaults_include_desktop_fast_path_tools(self):
        compose_text = DOCKER_COMPOSE_PATH.read_text(encoding="utf-8")
        agent_host_tools = parse_csv(extract_compose_default(compose_text, "OPENFIST_AGENT_HOST_TOOLS"))
        self.assertTrue(
            FAST_PATH_REQUIRED_TOOLS.issubset(agent_host_tools),
            f"docker-compose agent defaults missing fast-path tools: {sorted(FAST_PATH_REQUIRED_TOOLS - agent_host_tools)}",
        )

    def test_env_example_includes_desktop_fast_path_tools(self):
        env_text = ENV_EXAMPLE_PATH.read_text(encoding="utf-8")
        self.assertEqual(extract_env_assignment(env_text, "OPENFIST_HOST_CONTROL_ENABLED").lower(), "true")

        for key in ("OPENFIST_ALLOWED_HOST_TOOLS", "OPENFIST_AGENT_HOST_TOOLS"):
            values = parse_csv(extract_env_assignment(env_text, key))
            self.assertTrue(
                FAST_PATH_REQUIRED_TOOLS.issubset(values),
                f".env.example {key} missing fast-path tools: {sorted(FAST_PATH_REQUIRED_TOOLS - values)}",
            )


if __name__ == "__main__":
    unittest.main()