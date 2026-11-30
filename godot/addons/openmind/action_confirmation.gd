class_name ActionConfirmation
extends RefCounted
## Optional confirmation of `action`, with the rules of the Python `Adapter`.
##
## When enabled, the first accepted `action` only arms the confirmation
## ([signal armed]); a second `action` within [member window_s] seconds confirms
## it ([signal confirmed]) and is applied. `rest` keeps it armed (the decoder
## repeats `rest` every 0.5 s between the two gestures). A movement command, the
## end of the window, a context that no longer allows the action, a lost
## heartbeat or a decoder that is not `running` cancel it ([signal cancelled]
## with the same reasons as the Python events: `other_command`, `timeout`,
## `context_lost`, `heartbeat_lost`, `decoder_not_running`, `stopped`).
## An `action` outside its context (no door in front) passes through without
## arming: the scene ignores it as before.
##
## The setting (on / off and the window) is remembered in user://openmind.cfg.
## Times are seconds of any monotonic clock, given by the caller.

signal armed(window_s: float)
signal confirmed
signal cancelled(reason: String)

const DEFAULT_WINDOW_S := 5.0
const MIN_WINDOW_S := 1.0
const MAX_WINDOW_S := 15.0
const MOVEMENTS: Array[String] = ["left", "right", "forward"]

## Where the setting is remembered; tests point it to a scratch file.
static var settings_path := "user://openmind.cfg"

## Whether `action` needs a confirmation.
var enabled := true:
	set(value):
		if not value:
			cancel("stopped")
		enabled = value
## Seconds during which the second `action` confirms.
var window_s := DEFAULT_WINDOW_S:
	set(value):
		window_s = clampf(value, MIN_WINDOW_S, MAX_WINDOW_S)

var _armed_until := -1.0


## Whether a first `action` is waiting for its confirmation.
func is_armed() -> bool:
	return _armed_until >= 0.0


## Seconds left to confirm (0 when not armed).
func remaining(now: float) -> float:
	return maxf(_armed_until - now, 0.0) if is_armed() else 0.0


## Filter an accepted command; returns whether the scene should apply it.
## [param allowed]: whether the scene's context allows the action now.
func on_command(name: String, now: float, allowed: bool = true) -> bool:
	if not enabled:
		return true
	update(now, allowed)
	if name == "action":
		if is_armed():
			_armed_until = -1.0
			confirmed.emit()
			return true
		if not allowed:
			return true
		_armed_until = now + window_s
		armed.emit(window_s)
		return false
	if name in MOVEMENTS:
		cancel("other_command")
	return true  # rest keeps it armed


## Cancel when the window has closed or the context is lost; call it every frame.
func update(now: float, allowed: bool = true) -> void:
	if not is_armed():
		return
	if now >= _armed_until:
		cancel("timeout")
	elif not allowed:
		cancel("context_lost")


func cancel(reason: String) -> void:
	if is_armed():
		_armed_until = -1.0
		cancelled.emit(reason)


## Read the remembered setting (defaults: on, 5 s).
func load_saved() -> void:
	var config := ConfigFile.new()
	if config.load(settings_path) != OK:
		enabled = true
		window_s = DEFAULT_WINDOW_S
		return
	enabled = bool(config.get_value("confirmation", "enabled", true))
	window_s = float(config.get_value("confirmation", "window_s", DEFAULT_WINDOW_S))


## Remember [param on] and [param seconds] (clamped to the allowed range).
static func save(on: bool, seconds: float) -> void:
	var config := ConfigFile.new()
	config.load(settings_path)  # missing file: start empty
	config.set_value("confirmation", "enabled", on)
	config.set_value("confirmation", "window_s", clampf(seconds, MIN_WINDOW_S, MAX_WINDOW_S))
	config.save(settings_path)
