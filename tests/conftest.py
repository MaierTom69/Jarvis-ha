import pytest
pytest_plugins = "pytest_homeassistant_custom_component"

@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield

from homeassistant.setup import async_setup_component

@pytest.fixture(autouse=True)
async def core(hass):
    assert await async_setup_component(hass, "homeassistant", {})
    yield
