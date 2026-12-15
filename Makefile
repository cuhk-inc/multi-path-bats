BATS_DIR ?= $(abspath ../bats)
CB_DIR   ?= $(abspath ../buffer-management-module)
OUT_DIR  ?= $(abspath build)

.PHONY: all core live clean

all:
	$(MAKE) -C src BATS_DIR=$(BATS_DIR) CB_DIR=$(CB_DIR) OUT_DIR=$(OUT_DIR) all-bins

core:
	$(MAKE) -C src BATS_DIR=$(BATS_DIR) CB_DIR=$(CB_DIR) OUT_DIR=$(OUT_DIR) all

live:
	$(MAKE) -C src BATS_DIR=$(BATS_DIR) CB_DIR=$(CB_DIR) OUT_DIR=$(OUT_DIR) live

clean:
	$(MAKE) -C src OUT_DIR=$(OUT_DIR) clean
