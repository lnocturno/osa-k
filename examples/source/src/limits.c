// SPDX-License-Identifier: GPL-2.0-only

int clamp_count(int count)
{
	return count < 0 ? 0 : count;
}
