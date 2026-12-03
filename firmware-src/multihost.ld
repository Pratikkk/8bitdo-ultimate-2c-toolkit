/* SPDX-License-Identifier: GPL-3.0-or-later
 * Several Bluetooth devices (multihost.c, multihost.s), linked on its own: mh_count in the dead multi-word multiply at
 * 0x8544-0x86a0, the rest after the battery log's code in the dead soft-float subtraction (0x9a6c-0x9cac), and the two
 * hooks in stock's Bluetooth init. */
SECTIONS
{
	.mhcount 0x8544 : { *(.text.mh_count) }
	.mhcode 0x9a6c : { *(.text.mh_addr) *(.text*) *(.rodata*) }
	.mhhooka 0xa118 : { *(.mhhooka) }
	.mhhookb 0xa198 : { *(.mhhookb) }
	.rest : { *(.data*) *(.bss*) *(COMMON) }
	/DISCARD/ : { *(.comment) *(.TC32.attributes) }
}
ASSERT(mh_addr == 0x9a6c && mh_count == 0x8544, "an entry point is not first in its range")
ASSERT(SIZEOF(.mhcode) <= 0x9cac - 0x9a6c, "multihost.c doesn't fit before 0x9cac")
ASSERT(SIZEOF(.mhcount) <= 0x86a0 - 0x8544, "mh_count doesn't fit before 0x86a0")
ASSERT(SIZEOF(.mhhooka) == 4 && SIZEOF(.mhhookb) == 4, "a hook isn't one tjl")
ASSERT(SIZEOF(.rest) == 0, "unplaced data")
