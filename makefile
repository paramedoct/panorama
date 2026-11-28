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
	boot_unit="$$DESTDIR/etc/systemd/system/panorama-boot.service"
	enable_boot=false
	if [ -z "$$DESTDIR" ] && [ ! -e "$$boot_unit" ]; then
	  enable_boot=true
	fi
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
	bt_was_active=false
	if systemctl is-active --quiet panorama-bt.service; then
	  bt_was_active=true
	  systemctl stop panorama-bt.service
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
	install -m 0644 "$(ROOT_DIR)/systemd/panorama-bt.service" \
	  "$(DESTDIR)/etc/systemd/system/panorama-bt.service"
	install -m 0644 "$(ROOT_DIR)/systemd/panorama-boot.service" \
	  "$$boot_unit"
	systemctl daemon-reload
	if [ "$$enable_boot" = true ]; then
	  systemctl enable --now panorama-boot.service
	fi
	if [ "$$indicator_was_active" = true ]; then
	  systemctl start indicator.service
	fi
	if [ "$$was_active" = true ]; then
	  systemctl start panorama-wlan.service
	fi
	if [ "$$bt_was_active" = true ]; then
	  systemctl start panorama-bt.service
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
	if [ -e "$(DESTDIR)/etc/systemd/system/panorama-bt.service" ]; then
	  systemctl disable --now panorama-bt.service
	fi
	if [ -e "$(DESTDIR)/etc/systemd/system/panorama-boot.service" ]; then
	  systemctl disable --now panorama-boot.service
	fi
	rm -f "$(DESTDIR)/etc/systemd/system/panorama-wlan.service" \
	  "$(DESTDIR)/etc/systemd/system/panorama-boot.service" \
	  "$(DESTDIR)/etc/systemd/system/indicator.service" \
	  "$(DESTDIR)/etc/systemd/system/panorama-bt.service" \
	  "$(DESTDIR)/usr/local/bin/panorama"
	rm -rf "$(DESTDIR)/opt/panorama"
	systemctl daemon-reload
	echo "removed application; /var/lib/panorama was preserved"
