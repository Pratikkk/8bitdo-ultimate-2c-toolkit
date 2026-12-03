@ SPDX-License-Identifier: GPL-3.0-or-later
@ Several Bluetooth devices: the two calls in stock's Bluetooth init that go to multihost.c instead.
@ 0xa118: was tjl 0x1040c (the copy of the address that 0x11188 then sets).
	.section .mhhooka, "ax"
	tjl	mh_addr
@ 0xa198: was tjl 0x15ba0 (the bond count, which decides the directed advertising).
	.section .mhhookb, "ax"
	tjl	mh_count
