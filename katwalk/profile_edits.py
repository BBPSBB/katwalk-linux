"""Live tuning edits, shared by the desktop and its receiver under edit_lock."""

from dataclasses import replace

from . import config


class ProfileEdits:
    def __init__(self, initial):
        self.profile = config.list_profiles()[0]
        self.game = ""
        self.saved = initial
        self.customized = False
        self.personal = {}
        self.pending = {}

    @property
    def key(self):
        return ("game", self.game) if self.game else ("profile", self.profile)

    @property
    def dirty(self):
        return bool(self.personal) or self.key in self.pending

    @property
    def params(self):
        return replace(self.saved, **self.personal, **self.pending.get(self.key, {}))

    def state(self):
        return dict(profile_name=self.game or self.profile, dirty=self.dirty,
                    personal_dirty=bool(self.personal), profile_dirty=self.key in self.pending)

    def select(self, game=""):
        self.profile = config.list_profiles()[0]
        self.game = game
        self.saved, self.customized = config.load_game(game)
        # A calibration or shared setting change may have satisfied an edit.
        return self.update({**self.personal, **self.pending.get(self.key, {})})

    def update(self, values):
        local = self.pending.setdefault(self.key, {})
        for field, value in values.items():
            target = local if field in config.GAME_FIELDS else self.personal
            if value == getattr(self.saved, field):
                target.pop(field, None)
            else:
                target[field] = value
        if not local:
            del self.pending[self.key]
        return self.params

    def save(self):
        if self.dirty:
            config.save_edits(self.profile, self.game, self.pending.get(self.key, {}), self.personal)
        return self.revert()

    def revert(self):
        self.pending.pop(self.key, None)
        self.personal.clear()
        return self.select(self.game)

    def calibration_values(self):
        # A game-specific multiplier or binding never belongs to the guide.
        values = {k: v for k, v in self.personal.items()
                  if k in ("accuracy", "deadzone", "sprint_threshold", "sprint_cadence")}
        shared = self.pending.get(("profile", self.profile), {})
        if "speed_multiplier" in shared:
            values["speed_multiplier"] = shared["speed_multiplier"]
        return values

    def calibration_saved(self):
        for field in self.calibration_values():
            self.personal.pop(field, None)
        local = self.pending.get(("profile", self.profile), {})
        local.pop("speed_multiplier", None)
        if not local:
            self.pending.pop(("profile", self.profile), None)

    def use_shared(self):
        if not self.game:
            raise ValueError("Select a game first.")
        config.use_shared_settings(self.game)
        self.pending.pop(self.key, None)
        return self.select(self.game)

    def preview(self, name):
        preset = config.read_profile(name)
        if preset is None:
            raise ValueError("Profile unavailable.")
        # Loading a preset must never opt a new game in to a button press.
        return self.update(dict(speed_multiplier=preset.speed_multiplier,
                                sprint_button=preset.sprint_button,
                                sprint_enabled=int(bool(self.params.sprint_enabled and
                                                        preset.sprint_enabled and preset.sprint_button))))
