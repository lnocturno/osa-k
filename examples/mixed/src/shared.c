#if defined(__KERNEL__) == defined(USER_BUILD)
#error Expected exactly one target
#endif

int shared_value(void)
{
#ifdef __KERNEL__
	return 1;
#else
	return 2;
#endif
}
