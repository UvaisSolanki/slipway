def pytest_configure(config):
    config.addinivalue_line("markers", "disruptive: restarts parts of the platform, so it runs on its own instance")
