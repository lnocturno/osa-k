# A small stand-in for two separate builds, with no Linux headers required.
.PHONY: all ks us
all: ks us
ks: CPPFLAGS += -D__KERNEL__ -nostdinc
ks: driver.o kernel.o
us: CPPFLAGS += -DUSER_BUILD
us: shared.o static.o userspace.o vendor.o
shared.o: CFLAGS += -fPIC
driver.o shared.o static.o: src/shared.c
kernel.o: src/kernel.c
userspace.o: src/userspace.c
vendor.o: src/vendor.c

driver.o kernel.o shared.o static.o userspace.o vendor.o:
	$(CC) $(CPPFLAGS) $(CFLAGS) -c $< -o $@
