# The caller may already be running under a parallel GNU Make.
jobs = $(if $(filter -j%,$(MAKEFLAGS)),,-j$(BUILD_JOBS))

.PHONY: check
check:
	$(MAKE) $(jobs) -C "$(KERNEL_BUILD)" M="$(CURDIR)/src" modules
