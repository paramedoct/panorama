SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
.ONESHELL:
.DEFAULT_GOAL := all

ROOT_DIR := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
DESTDIR ?=
export DESTDIR

.PHONY: all clean

all:
	@if [ "$$(id -u)" -ne 0 ]; then
	  exec sudo -- make --no-print-directory -C "$(ROOT_DIR)" DESTDIR="$(DESTDIR)" all
	fi
	case "$$DESTDIR" in
	  ''|/*) ;;
	  *) echo "DESTDIR must be empty or absolute" >&2; exit 1 ;;
	esac
	was_active=false
	if systemctl is-active --quiet panorama-wlan.service; then
	  was_active=true
	  systemctl stop panorama-wlan.service
	fi
	indicator_was_active=false
	if systemctl is-active --quiet indicator.service; then
	  indicator_was_active=true
	  systemctl stop indicator.service
	fi
	ble_was_active=false
	if systemctl is-active --quiet panorama-ble.service; then
	  ble_was_active=true
	  systemctl stop panorama-ble.service
	fi
	install -d -m 0755 "$(DESTDIR)/opt/panorama" \
	  "$(DESTDIR)/etc/systemd/system" \
	  "$(DESTDIR)/usr/local/bin"
	python3 -m venv --system-site-packages "$(DESTDIR)/opt/panorama/venv"
	"$(DESTDIR)/opt/panorama/venv/bin/pip" install \
	  --quiet --disable-pip-version-check --no-build-isolation --no-deps --no-index \
	  "$(ROOT_DIR)"
	ln -sfn "$(DESTDIR)/opt/panorama/venv/bin/panorama" \
	  "$(DESTDIR)/usr/local/bin/panorama"
	install -m 0644 "$(ROOT_DIR)/systemd/panorama-wlan.service" \
	  "$(DESTDIR)/etc/systemd/system/panorama-wlan.service"
	install -m 0644 "$(ROOT_DIR)/systemd/indicator.service" \
	  "$(DESTDIR)/etc/systemd/system/indicator.service"
	install -m 0644 "$(ROOT_DIR)/systemd/panorama-ble.service" \
	  "$(DESTDIR)/etc/systemd/system/panorama-ble.service"
	systemctl daemon-reload
	if [ "$$indicator_was_active" = true ]; then
	  systemctl start indicator.service
	fi
	if [ "$$was_active" = true ]; then
	  systemctl start panorama-wlan.service
	fi
	if [ "$$ble_was_active" = true ]; then
	  systemctl start panorama-ble.service
	fi

clean:
	@if [ "$$(id -u)" -ne 0 ]; then
	  exec sudo -- make --no-print-directory -C "$(ROOT_DIR)" DESTDIR="$(DESTDIR)" clean
	fi
	case "$$DESTDIR" in
	  ''|/*) ;;
	  *) echo "DESTDIR must be empty or absolute" >&2; exit 1 ;;
	esac
	if [ -e "$(DESTDIR)/etc/systemd/system/panorama-wlan.service" ]; then
	  systemctl disable --now panorama-wlan.service
	fi
	if [ -e "$(DESTDIR)/etc/systemd/system/indicator.service" ]; then
	  systemctl disable --now indicator.service
	fi
	if [ -e "$(DESTDIR)/etc/systemd/system/panorama-ble.service" ]; then
	  systemctl disable --now panorama-ble.service
	fi
	rm -f "$(DESTDIR)/etc/systemd/system/panorama-wlan.service" \
	  "$(DESTDIR)/etc/systemd/system/indicator.service" \
	  "$(DESTDIR)/etc/systemd/system/panorama-ble.service" \
	  "$(DESTDIR)/usr/local/bin/panorama"
	rm -rf "$(DESTDIR)/opt/panorama"
	systemctl daemon-reload
	echo "removed application; /var/lib/panorama was preserved"
