import os

# the answer critic is one extra Apertus 70B call per turn; the unit tests mock the model call by call,
# so it is off here and tested on its own in test_critic.py
os.environ.setdefault("CRITIC_OFF", "1")
