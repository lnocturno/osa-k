/* Model a kernel-only dependency on a compiler-provided type. */
#if !defined(__KERNEL__) || !defined(__clang__)
#error This model is for Clang kernel actions only
#endif

#include <stddef.h>

typedef size_t kernel_size_t;
_Static_assert(sizeof(kernel_size_t) == sizeof(void *), "Unexpected kernel size");
