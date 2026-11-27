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
	if systemctl is-active --quiet survey-802.11.service; then
	  was_active=true
	  systemctl stop survey-802.11.service
	fi
	indicator_was_active=false
	if systemctl is-active --quiet survey-802.11-indicator.service; then
	  indicator_was_active=true
	  systemctl stop survey-802.11-indicator.service
	fi
	legacy_database="$(DESTDIR)/var/lib/survey-802.11/survey-802.11.db"
	database="$(DESTDIR)/var/lib/survey-802.11/db.sqlite3"
	if [ -e "$$legacy_database" ] && [ ! -e "$$database" ]; then
	  mv "$$legacy_database" "$$database"
	  for suffix in -wal -shm; do
	    if [ -e "$$legacy_database$$suffix" ]; then
	      mv "$$legacy_database$$suffix" "$$database$$suffix"
	    fi
	  done
	fi
	install -d -m 0755 "$(DESTDIR)/opt/survey-802.11" \
	  "$(DESTDIR)/etc/systemd/system" \
	  "$(DESTDIR)/usr/local/bin"
	python3 -m venv --system-site-packages "$(DESTDIR)/opt/survey-802.11/venv"
	"$(DESTDIR)/opt/survey-802.11/venv/bin/pip" install \
	  --quiet --disable-pip-version-check --no-build-isolation --no-deps --no-index \
	  "$(ROOT_DIR)"
	ln -sfn "$(DESTDIR)/opt/survey-802.11/venv/bin/survey-802.11" \
	  "$(DESTDIR)/usr/local/bin/survey-802.11"
	install -m 0644 "$(ROOT_DIR)/systemd/survey-802.11.service" \
	  "$(DESTDIR)/etc/systemd/system/survey-802.11.service"
	install -m 0644 "$(ROOT_DIR)/systemd/survey-802.11-indicator.service" \
	  "$(DESTDIR)/etc/systemd/system/survey-802.11-indicator.service"
	systemctl daemon-reload
	if [ "$$indicator_was_active" = true ]; then
	  systemctl start survey-802.11-indicator.service
	fi
	if [ "$$was_active" = true ]; then
	  systemctl start survey-802.11.service
	fi
	echo "installed; run: sudo systemctl enable --now survey-802.11.service survey-802.11-indicator.service"

clean:
	@if [ "$$(id -u)" -ne 0 ]; then
	  exec sudo -- make --no-print-directory -C "$(ROOT_DIR)" DESTDIR="$(DESTDIR)" clean
	fi
	case "$$DESTDIR" in
	  ''|/*) ;;
	  *) echo "DESTDIR must be empty or absolute" >&2; exit 1 ;;
	esac
	if [ -e "$(DESTDIR)/etc/systemd/system/survey-802.11.service" ]; then
	  systemctl disable --now survey-802.11.service
	fi
	if [ -e "$(DESTDIR)/etc/systemd/system/survey-802.11-indicator.service" ]; then
	  systemctl disable --now survey-802.11-indicator.service
	fi
	rm -f "$(DESTDIR)/etc/systemd/system/survey-802.11.service" \
	  "$(DESTDIR)/etc/systemd/system/survey-802.11-indicator.service" \
	  "$(DESTDIR)/usr/local/bin/survey-802.11"
	rm -rf "$(DESTDIR)/opt/survey-802.11"
	systemctl daemon-reload
	echo "removed application; /var/lib/survey-802.11 was preserved"
