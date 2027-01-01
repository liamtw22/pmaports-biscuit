# SPDX-License-Identifier: Apache-2.0
#
# MODIFIED FILE. This is a changed copy of
# linux_voice_assistant/models.py from OHF-Voice/linux-voice-assistant
# at release v2.2.1 (commit a9363adc83906b06fe9829e9a89f37b4922293fb),
#   https://github.com/OHF-Voice/linux-voice-assistant
# licensed under the Apache License 2.0 (LICENSES/Apache-2.0.txt).
# Changed by liamtw22 and contributors, 2026, for the Amazon Echo Dot
# (2nd gen) postmarketOS port. The upstream copyright is unchanged.
# Changes: sensor, switch and number registrations for
#   peripherals; the processed-microphone profile; wake-input gain and AGC
#   settings; atomic, locked preference saves in Preferences.save
#   (button_controls_locked is left out of the file while it is 0), with
#   ServerState.save_preferences() kept as the port's name for that save.
#   ServerState.duck_music ducks at the user's duck level for every owner,
#   and not at all when ducking is off (moved here from satellite.py).
"""Shared models."""

import asyncio
import json
import logging
import os
import tempfile
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Union

from .stop_word import StopWordRequests
from .timers import TimerAlarm, TimerList, TimerSync
from .wake_word.reload import WakeWordListReload, initial_step

if TYPE_CHECKING:
    from google.protobuf import message
    from pymicro_wakeword import MicroWakeWord
    from pyopen_wakeword import OpenWakeWord

    from .entity import (
        ActiveVoicePipelineSensorEntity,
        ButtonEventSensorEntity,
        ButtonLockEntity,
        ESPHomeEntity,
        LEDLightEntity,
        MediaPlayerEntity,
        MicSettingEntity,
        MuteSwitchEntity,
        StopWordSensitivityNumberEntity,
        ThinkingSoundEntity,
        TimerRingingSwitchEntity,
        VoicePipelineSelectEntity,
        WakeWord1SensitivityNumberEntity,
        WakeWord2SensitivityNumberEntity,
    )
    from .mpv_player import MpvMediaPlayer
    from .player.system_volume import SystemVolume
    from .satellite import VoiceSatelliteProtocol
    from .sendspin.player import SendspinPlayer

_LOGGER = logging.getLogger(__name__)
_PREFERENCES_LOCK = threading.Lock()

# BISCUIT: the duck factor when the user's level is unknown - before the
# peripheral has registered its Number, or on a device with no peripheral -
# which is upstream's own default.
DEFAULT_DUCK_FACTOR = 0.5


class WakeWordType(str, Enum):
    MICRO_WAKE_WORD = "micro"
    OPEN_WAKE_WORD = "openWakeWord"


@dataclass(frozen=True)
class DetectionResult:
    """Outcome of one wake word detection, common to both engines: the score and the threshold it crossed."""

    wake_word_id: str
    slot: int
    score: Optional[float] = None
    threshold: Optional[float] = None


@dataclass(frozen=True)
class WakeWordSelection:
    """Identifies one wake word in the preferences: the origin directory, the engine ("mww" or "oww") and the file name without extension."""

    origin: str
    engine: str
    file_id: str


@dataclass
class AvailableWakeWord:
    id: str
    type: WakeWordType
    wake_word: str
    trained_languages: List[str]
    wake_word_path: Path
    probability_cutoff: float = 0.7
    origin: str = ""
    file_id: str = ""

    @property
    def selection(self) -> WakeWordSelection:
        """The entry that is stored in the preferences for this wake word."""
        return WakeWordSelection(self.origin, "oww" if self.type == WakeWordType.OPEN_WAKE_WORD else "mww", self.file_id)

    def load(self) -> "Union[MicroWakeWord, OpenWakeWord]":
        if self.type == WakeWordType.MICRO_WAKE_WORD:
            from pymicro_wakeword import MicroWakeWord

            return MicroWakeWord.from_config(config_path=self.wake_word_path)

        if self.type == WakeWordType.OPEN_WAKE_WORD:
            from pyopen_wakeword import OpenWakeWord

            oww_model = OpenWakeWord.from_model(model_path=self.wake_word_path)
            setattr(oww_model, "wake_word", self.wake_word)

            return oww_model

        raise ValueError(f"Unexpected wake word type: {self.type}")


@dataclass
class SensorRegistration:
    """A read-only measurement a peripheral publishes. BISCUIT addition."""

    name: str
    object_id: str
    unit_of_measurement: str = ""
    device_class: str = ""
    accuracy_decimals: int = 0
    icon: str = "mdi:gauge"


@dataclass
class SwitchRegistration:
    """Capabilities a peripheral declares for one of its Switch entities.

    BISCUIT addition, mirroring NumberRegistration. A Number with two options
    would render as a dropdown; a real switch is a toggle, which is what an
    on/off setting should look like in Home Assistant.
    """

    name: str
    object_id: str
    icon: str = "mdi:toggle-switch"
    initial_value: bool = False


@dataclass
class NumberRegistration:
    """Capabilities a peripheral declares for one of its Number entities.

    BISCUIT addition. Sent with register_number after connecting; LVA
    materialises a MicSettingEntity, which is already a generic number rather
    than anything microphone-specific.
    """

    name: str
    object_id: str
    icon: str = "mdi:tune"
    min_value: float = 0.0
    max_value: float = 100.0
    initial_value: float = 0.0
    # When present, MicSettingEntity materialises as a Select rather than a
    # Number, and initial_value is a string drawn from this list.
    options: Optional[List[str]] = None


@dataclass
class LightRegistration:
    """Capabilities a peripheral declares for one of its Light entities.

    The peripheral sends this with the register_light command after
    connecting. LVA materialises a matching LEDLightEntity so HA can
    control it.
    """

    name: str
    object_id: str
    icon: str = "mdi:led-strip-variant"
    effects: List[str] = field(default_factory=list)
    supports_rgb: bool = True
    supports_brightness: bool = True
    # BISCUIT: colour temperature. The ring has no CCT channel, so the
    # peripheral synthesises an RGB approximation from the mireds value -
    # the same approach WLED takes on RGB-only strips.
    supports_color_temperature: bool = False
    min_mireds: float = 153.0   # ~6500K
    max_mireds: float = 500.0   # ~2000K


@dataclass
class Preferences:
    active_wake_words: List[Union[WakeWordSelection, str, None]] = field(default_factory=list)  # a plain string is a value of an older version, see migrations.py
    volume: Optional[float] = None
    thinking_sound: int = 0  # 0 = disabled, 1 = enabled
    button_controls_locked: int = 0  # 0 = buttons enabled (default), 1 = buttons locked
    muted: int = 0  # 0 = microphone active (default), 1 = muted
    voice_pipeline: str = "standard"  # standard (default), second_verification or incubator, see pipeline/choice.py
    wake_word_1_sensitivity: Optional[float] = None
    wake_word_2_sensitivity: Optional[float] = None
    stop_word_sensitivity: Optional[float] = None

    mic_auto_gain: int = 0
    mic_noise_suppression: int = 0
    mic_volume: int = 100  # 0–100, default maximum
    # Names the complete upstream AFE profile when LVA receives processed audio.
    # None retains the generic/upstream LVA behaviour for other devices.
    mic_input_profile: Optional[str] = None
    applied_migrations: List[int] = field(default_factory=list)  # numbers of the one-time migrations that already ran
    # Set when the names of the wake words in Home Assistant changed and its selection still has to be restored, see wake_word/reload.py.
    wake_word_names_changed: bool = False
    # Set when LVA fell back to its default wake words and Home Assistant has not shown them in its wake word select yet, see wake_word/reload.py.
    default_wake_words_pending: bool = False
    timers: List[Dict[str, Any]] = field(default_factory=list)  # the timer list, see timers.py
    # Group volume of a Sendspin player before and after ducking (``duck`` mode). Set only while ducked, so that a restart can restore it.
    sendspin_ducked_from: Optional[int] = None
    sendspin_ducked_to: Optional[int] = None
    # Volume of the Sendspin stream in the sound server before and after ducking (``pulse`` mode), 1.0 is 100 %. Set until it is restored.
    sendspin_stream_ducked_from: Optional[float] = None
    sendspin_stream_ducked_to: Optional[float] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Preferences":
        """
        Build preferences from a loaded preferences.json, ignoring keys this version does not know.
        :param data: Parsed content of the preferences file.
        """
        known_keys = {f.name for f in fields(cls)}
        unknown_keys = sorted(set(data) - known_keys)
        if unknown_keys:
            _LOGGER.warning("Ignoring unknown preferences: %s", ", ".join(unknown_keys))

        values = {key: value for key, value in data.items() if key in known_keys}
        if "active_wake_words" in values:
            values["active_wake_words"] = [WakeWordSelection(**word) if isinstance(word, dict) else word for word in values["active_wake_words"]]

        return cls(**values)

    def save(self, path: Path) -> None:
        """
        Write the preferences as JSON, creating missing parent directories.
        :param path: Preferences file to write.

        BISCUIT: atomic and locked. Volume callbacks, Home Assistant entity
        handlers, the timer list and peripheral events may save from different
        threads. A same-directory temporary file plus fsync/replace guarantees
        that a reboot or overlapping save can never leave the persistent JSON
        truncated.
        """
        _LOGGER.debug("Saving preferences: %s", path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Optional[str] = None
        with _PREFERENCES_LOCK:
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=path.parent,
                    prefix=f".{path.name}.",
                    delete=False,
                ) as preferences_file:
                    temporary_path = preferences_file.name
                    saved = asdict(self)
                    # BISCUIT: not written while it is the default, so an older
                    # voice assistant (Preferences(**dict)) still loads the file.
                    if not saved.get("button_controls_locked"):
                        saved.pop("button_controls_locked", None)
                    json.dump(saved, preferences_file, ensure_ascii=False, indent=4)
                    preferences_file.write("\n")
                    preferences_file.flush()
                    os.fsync(preferences_file.fileno())
                os.replace(temporary_path, path)
                temporary_path = None
            finally:
                if temporary_path is not None:
                    try:
                        os.unlink(temporary_path)
                    except FileNotFoundError:
                        pass


@dataclass
class ServerState:
    name: str
    friendly_name: str
    mac_address: str
    ip_address: str
    network_interface: str
    version: str
    esphome_version: str
    entities: "List[ESPHomeEntity]"
    available_wake_words: "Dict[str, AvailableWakeWord]"
    wake_words: "Dict[str, Union[MicroWakeWord, OpenWakeWord]]"
    active_wake_words: Set[str]
    stop_word: "MicroWakeWord"
    music_player: "MpvMediaPlayer"
    tts_player: "MpvMediaPlayer"
    alarm_player: "MpvMediaPlayer"
    wakeup_sound: str
    start_listening_sound: str
    processing_sound: str
    timer_finished_sound: str
    mute_sound: str
    unmute_sound: str
    pipeline_ended_sound: str
    button_double_press_sound: str
    button_triple_press_sound: str
    button_long_press_sound: str
    preferences: Preferences
    preferences_path: Path
    wake_word_root: Path
    continue_conversation_delay: float = 0.5  # seconds to wait after TTS before opening mic
    # ESPHome API encryption key (32 bytes); None serves plaintext only.
    noise_psk: Optional[bytes] = None
    # Sendspin player controlled through its control socket, None if the Sendspin bridge is off.
    sendspin_player: "Optional[SendspinPlayer]" = None

    continue_conversation_sound: str = ""
    media_player_entity: "Optional[MediaPlayerEntity]" = None
    satellite: "Optional[VoiceSatelliteProtocol]" = None
    connections: "List[VoiceSatelliteProtocol]" = field(default_factory=list)
    client_disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    mute_switch_entity: "Optional[MuteSwitchEntity]" = None
    # Hardware mute of the microphone, as a version 2 peripheral reported it. None until it has said so. LVA only keeps these for its
    # own processing: its own mute (``muted``) is not changed by them, and nothing is passed on to Home Assistant.
    hardware_muted: Optional[bool] = None
    hardware_mute_type: Optional[str] = None  # none, changeable or read_only
    thinking_sound_entity: "Optional[ThinkingSoundEntity]" = None
    timer_ringing_entity: "Optional[TimerRingingSwitchEntity]" = None
    voice_pipeline_entity: "Optional[VoicePipelineSelectEntity]" = None
    active_voice_pipeline_entity: "Optional[ActiveVoicePipelineSensorEntity]" = None
    button_event_sensor_entity: "Optional[ButtonEventSensorEntity]" = None

    # Lights declared by peripherals via register_light. Survives HA
    # reconnects so the satellite can rebuild its entities whenever it
    # is constructed again.
    pending_lights: "List[LightRegistration]" = field(default_factory=list)
    # BISCUIT: Numbers declared by peripherals via register_number. Same
    # lifetime rules as pending_lights - the satellite is rebuilt on every HA
    # reconnect, so the declaration has to outlive it.
    pending_numbers: "List[NumberRegistration]" = field(default_factory=list)
    # BISCUIT: read-only measurements declared via register_sensor.
    pending_sensors: "List[SensorRegistration]" = field(default_factory=list)
    pending_switches: "List[SwitchRegistration]" = field(default_factory=list)
    peripheral_sensor_entities: "Dict[str, Any]" = field(default_factory=dict)
    # Current value of each peripheral Number, keyed by object_id. Held here
    # rather than in the entity because the entity is recreated on reconnect and
    # the value must not reset to its default when Home Assistant drops.
    peripheral_number_values: "Dict[str, float]" = field(default_factory=dict)
    peripheral_switch_values: "Dict[str, bool]" = field(default_factory=dict)
    # Materialised LightEntities keyed by object_id, so light_command
    # events can be routed back to the right peripheral hardware.
    led_light_entities: "Dict[str, LEDLightEntity]" = field(default_factory=dict)

    # True once a peripheral sends register_button. Gates creation of
    # ButtonEventSensorEntity so the HA device page only shows the button
    # entity when hardware that actually supports button presses is present.
    # Survives HA reconnects so the entity is re-registered automatically.
    pending_button: bool = False

    # True once a peripheral sends register_button_lock. Gates creation of
    # ButtonLockEntity so the HA device page only shows the "Disable button
    # controls" switch when hardware that actually supports it is present.
    # Survives HA reconnects so the entity is re-registered automatically.
    pending_button_lock: bool = False
    button_lock_entity: "Optional[ButtonLockEntity]" = None

    # Optional peripheral WebSocket API (LEDs, buttons, HAT boards).
    # Assigned in __main__ before the event loop starts.
    peripheral_api: "Optional[Any]" = None  # PeripheralAPIServer at runtime

    sensitivity_1_number_entity: "Optional[WakeWord1SensitivityNumberEntity]" = None
    sensitivity_2_number_entity: "Optional[WakeWord2SensitivityNumberEntity]" = None
    stop_sensitivity_number_entity: "Optional[StopWordSensitivityNumberEntity]" = None
    mic_gain_entity: "Optional[MicSettingEntity]" = None
    mic_noise_suppression_entity: "Optional[MicSettingEntity]" = None
    mic_volume_entity: "Optional[MicSettingEntity]" = None
    wake_words_changed: bool = False
    refractory_seconds: float = 0.0
    thinking_sound_enabled: bool = False
    # Select "Voice pipeline": the chosen pipeline (a PipelineChoice value), see pipeline/choice.py
    voice_pipeline: str = "standard"
    continue_conversation_sound_enabled: bool = False
    button_controls_locked: bool = False
    output_only: bool = False
    muted: bool = False
    # --enable-remote-unmute: Home Assistant may mute and unmute. If False, only a peripheral can unmute.
    remote_unmute_enabled: bool = True
    connected: bool = False
    # Number of entities in the entity list Home Assistant read last, to see whether peripherals added entities it misses
    entities_read_by_home_assistant: int = 0
    volume: float = 1.0
    # The volume of the sinks in the sound server (--enable-volume-hardware-sync 1), None when the mpv players get the volume. See player/system_volume.py.
    system_volume: "Optional[SystemVolume]" = None
    oww_probability_cutoff: float = 0.7  # Dynamic threshold for OpenWakeWord
    oww_second_probability_cutoff: float = 0.7  # Dynamic threshold for second OpenWakeWord
    oww_stop_probability_cutoff: float = 0.5  # Dynamic threshold for Stop word
    wake_word_1_threshold: float = 0.7
    wake_word_2_threshold: float = 0.7
    stop_word_threshold: float = 0.5
    mic_auto_gain: int = 0
    mic_noise_suppression: int = 0
    mic_volume: int = 100  # 0–100, default maximum
    audio_input_channels: int = 1  # number of mic channels to capture
    timer_max_ring_seconds: float = 900.0
    # The timer list. It outlives the connection to Home Assistant and is stored in the preferences.
    timers: TimerList = field(default_factory=TimerList)
    # Who wants the stop word right now (reply, announcement, ringing timer)
    stop_word_requests: StopWordRequests = field(default_factory=StopWordRequests, repr=False)

    # Rings the timers of the list. Created with the state, see __post_init__.
    timer_alarm: TimerAlarm = field(init=False, repr=False)
    # Seconds the clock of Home Assistant is ahead of the own clock, see home_assistant_time.py. Not stored.
    home_assistant_time_offset: float = 0.0
    # Requests for the timer list of Home Assistant, see TimerSync in timers.py.
    timer_sync: TimerSync = field(default_factory=TimerSync)
    listen_during_wake_sound: bool = False
    processed_mic_input: bool = False
    mic_input_profile: Optional[str] = None
    # Fixed classifier-front-end calibration. The Home Assistant command
    # stream always retains the byte-transparent AFE level.
    wake_input_gain: float = 1.0
    # None keeps the fixed-gain behaviour; a dict of WakeInputAgc kwargs
    # switches the wake/stop-model branch to level normalisation.
    wake_input_agc: Optional[Dict[str, float]] = None
    # Download of wake words chosen in Home Assistant, see wake_word/download.py. A newer selection cancels it, also from a new connection.
    wake_word_download: "Optional[asyncio.Task]" = None

    # Step of making Home Assistant read the wake word list again, see wake_word/reload.py. Not stored; starts from the preferences.
    wake_word_list_reload: WakeWordListReload = WakeWordListReload.NONE

    def __post_init__(self) -> None:
        self.timer_alarm = TimerAlarm(self)
        self.wake_word_list_reload = initial_step(
            wake_word_names_changed=self.preferences.wake_word_names_changed,
            default_wake_words_pending=self.preferences.default_wake_words_pending,
        )

    def broadcast(self, msgs: "Iterable[message.Message]") -> None:
        """Send messages to every connected API client.

        Entity state changes that happen asynchronously (not in response to a
        request) must reach *all* subscribed clients, not just whichever
        connection happens to be referenced by an entity's ``server``. Without
        this fan-out a second API client leaves Home Assistant stuck on a stale
        state (e.g. ``playing`` after playback has finished).
        """
        messages = list(msgs)
        if not messages:
            return
        for connection in list(self.connections):
            connection.send_messages(messages)

    def save_preferences(self) -> None:
        """Save the preferences to the preferences file (atomic and locked, see Preferences.save). BISCUIT: the port's name."""
        self.preferences.save(self.preferences_path)

    def duck_music(self, owner: str) -> None:
        """
        Duck the music: LVA's own music player and a Sendspin player. It stays ducked until every owner has called :meth:`unduck_music`.
        :param owner: ``conversation``, ``timer`` (ringing) or ``announce`` (voice announcements).

        BISCUIT: the duck factor follows the user's setting (:meth:`duck_factor`), for every owner, and
        ducking that is off on the settings page does not duck at all.
        """
        factor = self.duck_factor()
        if factor >= 1.0:
            _LOGGER.debug("Not ducking music for %s: ducking is off", owner)
            return
        _LOGGER.debug("Ducking music for %s (factor=%.2f)", owner, factor)
        self.music_player.duck(owner=owner, factor=factor)
        if self.sendspin_player is not None:
            self.sendspin_player.duck(factor=factor, owner=owner)

    def duck_factor(self) -> float:
        """
        BISCUIT: the volume factor while ducked, from the peripheral's duck settings.

        On this device every other audio source is ducked by the peripheral agent at a level the user sets from
        Home Assistant, so a fixed 0.5 here meant Home Assistant media ignored the slider that governed everything
        else. The peripheral pushes the switch and the level whenever its settings change.
        :return: 1.0 when ducking is off, else the level (0.0-1.0), DEFAULT_DUCK_FACTOR when it is unknown.
        """
        if self.peripheral_switch_values.get("duck_enabled") is False:
            return 1.0
        level = self.peripheral_number_values.get("duck_level")
        if level is None:
            return DEFAULT_DUCK_FACTOR
        try:
            return max(0.0, min(1.0, float(level) / 100.0))
        except (TypeError, ValueError):
            return DEFAULT_DUCK_FACTOR

    def unduck_music(self, owner: str) -> None:
        """
        End the ducking of an owner. The music returns when no owner is left.
        :param owner: The owner that called :meth:`duck_music`.
        """
        self.music_player.unduck(owner=owner)
        if self.sendspin_player is not None:
            self.sendspin_player.unduck(owner=owner)

    def persist_volume(self, volume: float) -> None:
        """Persist the normalized media volume (0.0 - 1.0)."""
        clamped_volume = max(0.0, min(1.0, volume))
        _LOGGER.debug(
            "persist_volume called: new=%s, current=%s, prefs=%s",
            clamped_volume,
            self.volume,
            self.preferences.volume,
        )

        if abs(self.volume - clamped_volume) < 0.0001 and self.preferences.volume is not None and abs(self.preferences.volume - clamped_volume) < 0.0001:
            _LOGGER.debug("Skipping save - volume unchanged")
            return

        previous_muted = self.volume == 0.0
        self.volume = clamped_volume
        self.preferences.volume = clamped_volume
        _LOGGER.info("Saving volume %s to %s", clamped_volume, self.preferences_path)
        self.preferences.save(self.preferences_path)
        _LOGGER.info("Volume saved successfully")

        # Notify peripheral container (thread-safe; may be called from mpv callbacks)
        api = self.peripheral_api
        if api is not None:
            from .peripheral_api import LVAEvent  # local import avoids circular dep

            api.emit_event_sync(LVAEvent.VOLUME_CHANGED, {"volume": round(clamped_volume, 3)})

            new_muted = clamped_volume == 0.0
            if previous_muted != new_muted:
                api.emit_event_sync(LVAEvent.VOLUME_MUTED, {"muted": new_muted})

    def persist_mic_gain(self, gain: float) -> None:
        """Persist the microphone auto gain value."""
        gain_int = int(gain)
        if self.mic_auto_gain == gain_int and self.preferences.mic_auto_gain == gain_int:
            return

        self.mic_auto_gain = gain_int
        self.preferences.mic_auto_gain = gain_int
        self.preferences.save(self.preferences_path)

    def persist_mic_noise(self, noise: float) -> None:
        """Persist the microphone noise suppression value."""
        noise_int = int(noise)
        if self.mic_noise_suppression == noise_int and self.preferences.mic_noise_suppression == noise_int:
            return

        self.mic_noise_suppression = noise_int
        self.preferences.mic_noise_suppression = noise_int
        self.preferences.save(self.preferences_path)

    def persist_mic_volume(self, volume: float) -> None:
        """Persist the microphone input volume (0–100)."""
        volume_int = max(0, min(100, int(round(volume))))
        if self.mic_volume == volume_int and self.preferences.mic_volume == volume_int:
            return

        self.mic_volume = volume_int
        self.preferences.mic_volume = volume_int
        _LOGGER.info("Saving mic_volume %s to %s", volume_int, self.preferences_path)
        self.preferences.save(self.preferences_path)

    def persist_timers(self) -> None:
        """Store the timer list in the preferences file."""
        self.preferences.timers = self.timers.to_dicts()
        self.preferences.save(self.preferences_path)


def initial_stop_word_threshold(saved_sensitivity: Optional[float], model_cutoff: float) -> float:
    """
    Resolve the stop word probability cutoff to start from, clamped to 0.0-1.0.
    :param saved_sensitivity: Value persisted in preferences, or None if it has never been set.
    :param model_cutoff: ``probability_cutoff`` of the stop word model, used when nothing is persisted.
    """
    if saved_sensitivity is None:
        _LOGGER.debug("No stop word sensitivity stored, using the cutoff %.3f of the stop word model", model_cutoff)
        return max(0.0, min(1.0, float(model_cutoff)))

    return max(0.0, min(1.0, float(saved_sensitivity)))
