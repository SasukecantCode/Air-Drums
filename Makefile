# Air-Drums / Two ADXL345 test Makefile
# Usage examples:
#   make ports
#   make compile
#   make upload
#   make monitor
#   make upload monitor

# Reference (step-by-step):
#   Step-1: See which port/board is connected
#     make ports   # (or: make port)
#
#   Step-2: Upload the 2x ADXL345 test sketch (test.ino)
#     make upload INO=test.ino
#
#   Step-3: Watch the serial output (Ctrl+C to stop)
#     make monitor
#
#   Step-4: Reset the board (useful if Serial gets stuck)
#     make reset
#
# Pick which sketch to build:
#   - Default uses SKETCH=<sketch-folder>
#   - Or provide INO=<path/to/file.ino> to stage and build any single-file sketch
#
# Examples:
#   make upload INO=test.ino
#   make upload INO=Air-Drums.ino FQBN=arduino:avr:uno
#
# Override defaults like:
#   make upload PORT=/dev/ttyUSB1
#   make upload FQBN=arduino:avr:uno

PORT ?= /dev/ttyUSB0
FQBN ?= arduino:avr:nano
SKETCH ?= TwoADXL345Test
INO ?=
BAUD ?= 115200
SERIAL_GROUP ?= uucp

CAL_SECS ?= 3
THRESH ?= 0
ZPLANE ?= 0
ZVERT ?= 0
MODE ?= z
STABLE ?= 1
COOLDOWN ?= 200
CAL_FILE ?= calibration.json

# Alias: allow `THRES=123` instead of `THRESH=123`
# (If you explicitly set THRESH on the command line, it wins.)
ifneq ($(strip $(THRES)),)
	ifneq ($(origin THRESH),command line)
		THRESH := $(THRES)
	endif
endif

STAGE_DIR ?= .make_sketch

ARDUINO_CLI ?= arduino-cli

PYTHON ?= python3

.PHONY: help port ports cores prep compile upload upload-clean monitor upload-monitor reset sound sound-debug sound-with-logs cal-monitor clean check-perms
.PHONY: calibrate

ifeq ($(strip $(INO)),)
SKETCH_DIR := $(SKETCH)
else
SKETCH_NAME := $(basename $(notdir $(INO)))
SKETCH_DIR := $(STAGE_DIR)/$(SKETCH_NAME)
STAGED_INO := $(SKETCH_DIR)/$(SKETCH_NAME).ino
endif

help:
	@echo "Targets:"
	@echo "  ports (port)   - List connected serial ports/boards"
	@echo "  cores          - List installed Arduino cores"
	@echo "  compile        - Compile current sketch for $(FQBN)"
	@echo "  upload         - Upload to $(PORT) (runs via 'sg $(SERIAL_GROUP)' for permissions)"
	@echo "  upload-clean   - Clean rebuild + upload (bypasses cached builds)"
	@echo "  monitor        - Serial monitor on $(PORT) @ $(BAUD) (via 'sg $(SERIAL_GROUP)')"
	@echo "  upload-monitor - Upload then monitor"
	@echo "  reset          - Pulse DTR on $(PORT) to reset the board (via 'sg $(SERIAL_GROUP)')"
	@echo "  calibrate      - Average XYZ for CAL_SECS and save $(CAL_FILE)"
	@echo "  sound          - Play WAVs on orientation changes (via 'sg $(SERIAL_GROUP)')"
	@echo "  sound-debug    - Same as sound, but prints parsed/calibrated values"
	@echo "  sound-with-logs - Live sound + logs (recommended)"
	@echo "  cal-monitor     - Print calibrated XYZ (no audio)"
	@echo "  clean          - Remove staged sketch folder ($(STAGE_DIR))"
	@echo "  check-perms    - Show $(PORT) permissions and your groups"
	@echo ""
	@echo "Sketch selection:"
	@echo "  - Default: uses SKETCH=$(SKETCH) (a sketch folder)"
	@echo "  - Or: make <target> INO=path/to/file.ino (stages into $(STAGE_DIR)/<name>/)"

ports:
	@$(ARDUINO_CLI) board list

port: ports

cores:
	@$(ARDUINO_CLI) core list

prep:
ifeq ($(strip $(INO)),)
	@true
else
	@mkdir -p $(SKETCH_DIR)
	@cp -f $(INO) $(STAGED_INO)
endif

compile: prep
	@$(ARDUINO_CLI) compile -b $(FQBN) $(SKETCH_DIR)

upload: prep
	@sg $(SERIAL_GROUP) -c "$(ARDUINO_CLI) upload -p $(PORT) -b $(FQBN) $(SKETCH_DIR)"

upload-clean: prep
	@sg $(SERIAL_GROUP) -c "$(ARDUINO_CLI) compile -u --clean -p $(PORT) -b $(FQBN) $(SKETCH_DIR)"

monitor:
	@sg $(SERIAL_GROUP) -c "$(ARDUINO_CLI) monitor -p $(PORT) -c baudrate=$(BAUD)"

upload-monitor: upload monitor

reset:
	@sg $(SERIAL_GROUP) -c "$(PYTHON) tools/reset_serial.py --port $(PORT)"

calibrate:
	@sg $(SERIAL_GROUP) -c "$(PYTHON) host/calibrate_offsets.py --port $(PORT) --baud $(BAUD) --seconds $(CAL_SECS) --out $(CAL_FILE)"

sound:
	@sg $(SERIAL_GROUP) -c "exec $(PYTHON) host/orientation_sounds.py --port $(PORT) --baud $(BAUD) --map sound_map.json --calibration-file $(CAL_FILE) --calibrate-seconds 0 --threshold $(THRESH) --mode $(MODE) --z-plane $(ZPLANE) --z-vert $(ZVERT) --stable-count $(STABLE) --cooldown-ms $(COOLDOWN) --swing-calibrate"

sound-debug:
	@sg $(SERIAL_GROUP) -c "exec $(PYTHON) host/orientation_sounds.py --port $(PORT) --baud $(BAUD) --map sound_map.json --calibration-file $(CAL_FILE) --calibrate-seconds 0 --threshold $(THRESH) --mode $(MODE) --z-plane $(ZPLANE) --z-vert $(ZVERT) --stable-count $(STABLE) --cooldown-ms $(COOLDOWN) --swing-calibrate --print"

guide:
	@sg $(SERIAL_GROUP) -c "exec $(PYTHON) host/orientation_sounds.py --port $(PORT) --baud $(BAUD) --calibration-file $(CAL_FILE) --calibrate-seconds 0 --threshold $(THRESH) --mode $(MODE) --z-plane $(ZPLANE) --z-vert $(ZVERT) --stable-count $(STABLE) --cooldown-ms $(COOLDOWN) --guide"

sound-with-logs: sound-debug

cal-monitor:
	@sg $(SERIAL_GROUP) -c "exec $(PYTHON) host/orientation_sounds.py --port $(PORT) --baud $(BAUD) --map sound_map.json --calibration-file $(CAL_FILE) --calibrate-seconds 0 --threshold $(THRESH) --mode $(MODE) --z-plane $(ZPLANE) --z-vert $(ZVERT) --stable-count $(STABLE) --cooldown-ms $(COOLDOWN) --print --no-play"

clean:
	@rm -rf $(STAGE_DIR)

check-perms:
	@echo "Device:" && ls -l $(PORT) || true
	@echo "Groups:" && groups || true
	@echo "If you see 'Permission denied' on upload, add yourself to the device group (often 'uucp' on Arch):"
	@echo "  sudo usermod -aG $(SERIAL_GROUP) $$USER"
	@echo "Then log out/in (or reboot) for it to apply."
