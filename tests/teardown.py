"""Remove the app containers, networks and images of this test instance, found by label."""
from slipway import config, engine

assert config.INSTANCE != "slipway", "never point this at the real instance"
for c in engine.list_containers("app"):
    engine.remove_app(c["Id"], grace=0)
for n in engine.list_networks():
    engine.remove_network(n["Name"])
for tag in engine.list_image_tags():
    engine.remove_image(tag)
