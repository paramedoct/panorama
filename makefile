SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
.DEFAULT_GOAL := all

ROOT_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
DESTDIR ?=
export DESTDIR

INDICATOR_UNIT := indicator.service
BOOT_UNIT := panorama-boot.service
UPGRADE_UNITS := panorama-wlan.service $(INDICATOR_UNIT) panorama-bt.service
RESTART_UNITS := $(INDICATOR_UNIT) $(filter-out $(INDICATOR_UNIT),$(UPGRADE_UNITS))
UNITS := $(UPGRADE_UNITS) $(BOOT_UNIT)

.PHONY: all clean

all:
	@if [ "$$(id -u)" -ne 0 ]; then
	  exec sudo -- make --no-print-directory -C "$(ROOT_DIR)" DESTDIR="$(DESTDIR)" all
	fi
	case "$$DESTDIR" in
	  ''|/*) ;;
	  *) echo "DESTDIR must be empty or absolute" >&2; exit 1 ;;
	esac
	unit_dir="$$DESTDIR/etc/systemd/system"
	enable_boot=false
	if [ -z "$$DESTDIR" ] && [ ! -e "$$unit_dir/$(BOOT_UNIT)" ]; then
	  enable_boot=true
	fi
	restart_services() {
	  local status=$$1 unit restart_status
	  shift
	  for unit in $(RESTART_UNITS); do
	    case " $$* " in
	      *" $$unit "*)
	        systemctl start "$$unit" || {
	          restart_status=$$?
	          if [ "$$status" -eq 0 ]; then status=$$restart_status; fi
	        }
	        ;;
	    esac
	  done
	  exit "$$status"
	}
	set --
	trap 'restart_services "$$?" "$$@"' EXIT
	for unit in $(UPGRADE_UNITS); do
	  if systemctl is-active --quiet "$$unit"; then
	    set -- "$$@" "$$unit"
	    systemctl stop "$$unit"
	  fi
	done
	install -d -m 0755 "$(DESTDIR)/opt/panorama" \
	  "$$unit_dir" \
	  "$(DESTDIR)/usr/local/bin"
	python3 -m venv --system-site-packages "$(DESTDIR)/opt/panorama/venv"
	"$(DESTDIR)/opt/panorama/venv/bin/pip" install \
	  --quiet --disable-pip-version-check --no-build-isolation --no-deps --no-index \
	  "$(ROOT_DIR)"
	ln -sfn "$(DESTDIR)/opt/panorama/venv/bin/panorama" \
	  "$(DESTDIR)/usr/local/bin/panorama"
	for unit in $(UNITS); do
	  install -m 0644 "$(ROOT_DIR)/systemd/$$unit" "$$unit_dir/$$unit"
	done
	systemctl daemon-reload
	if [ "$$enable_boot" = true ]; then
	  systemctl enable --now "$(BOOT_UNIT)"
	fi

clean:
	@if [ "$$(id -u)" -ne 0 ]; then
	  exec sudo -- make --no-print-directory -C "$(ROOT_DIR)" DESTDIR="$(DESTDIR)" clean
	fi
	case "$$DESTDIR" in
	  ''|/*) ;;
	  *) echo "DESTDIR must be empty or absolute" >&2; exit 1 ;;
	esac
	unit_dir="$$DESTDIR/etc/systemd/system"
	set --
	for unit in $(UNITS); do
	  if [ -e "$$unit_dir/$$unit" ]; then
	    systemctl disable --now "$$unit"
	  fi
	  set -- "$$@" "$$unit_dir/$$unit"
	done
	rm -f "$$@" "$(DESTDIR)/usr/local/bin/panorama"
	rm -rf "$(DESTDIR)/opt/panorama"
	systemctl daemon-reload
	echo "removed application; /var/lib/panorama was preserved"
