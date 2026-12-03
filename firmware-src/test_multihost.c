/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Native test of multihost.c (cc -DHOST): a model of the bond table (Telink's: at most 4, oldest first, the oldest
 * dropped when full, a host's own record replaced when it pairs again) and of hosts that remember the addresses they
 * paired with. Each start runs mh_addr and mh_count as 0xa10c would. Run by test.py. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef unsigned char u8; typedef unsigned int u32;
void mh_addr(u8 *dst, u8 *src, u32 n);
u32 mh_count(void);

u32 RAW_WORD; u8 PAIRING, PA_IN;
static u8 FLASH[0x1000]; static int writes, protect;
static u8 bonds[4][64]; static u32 nb;
static int reorder; /* a reconnecting host's record moves to newest (0x16370), if the stack does it */

void flash_read(u32 a, u32 n, u8 *d) { memcpy(d, FLASH + (a - 0x7b000), n); }
void flash_write(u32 a, u32 n, u8 *d) { if (!protect) memcpy(FLASH + (a - 0x7b000), d, n); }
void flash_erase(u32 a) { if (a != 0x7b000) { printf("erase %x\n", a); exit(1); } if (!protect) memset(FLASH, 0xff, sizeof FLASH); writes++; }
void flash_unlock(void) { protect = 0; }
u32 stock_crc(u8 *p, u32 n) { u32 c = 0xffff; while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = c & 1 ? c >> 1 ^ 0xa001 : c >> 1; } return c; }
void copy(void *d, const void *s, u32 n) { memmove(d, s, n); }
u32 differ(const void *a, const void *b, u32 n) { return memcmp(a, b, n) != 0; }
u32 bond_count(void) { return nb; }
u32 bond_load(u32 i, u8 *r) { if (i >= nb) { printf("load %u of %u\n", i, nb); exit(1); } memcpy(r, bonds[i], 64); return 1; }
void bond_delete(u32 i) { if (i >= nb) exit(1); memmove(bonds[i], bonds[i + 1], (nb - i - 1) * 64); nb--; }

/* hosts: an identity byte and the controller addresses (low byte) each one paired with */
enum { MAC, PHONE, SWITCH, PC, TV, TABLET, OLD1, OLD2, OLD3, HOSTS };
static u8 knows[HOSTS][256];
static u8 keys; /* each pairing gets its own keys */
/* the phone and the tablet pair from a new private address each time and give an identity; the others pair from their
 * public address and give none (all zero), as two of a real controller's old records do */
static int private(int h) { return h == PHONE || h == TABLET; }
static void rec(u8 *r, int h)
{
	memset(r, 0, 64); r[0] = 0x9a; r[20] = ++keys;
	if (private(h)) { r[1] = 1; r[2] = keys; r[7] = 0x40; r[10] = 0x40 + h; } else r[2] = 0x40 + h;
}
static int host_of(const u8 *r) { return r[1] ? r[10] - 0x40 : r[2] - 0x40; }
static int find(int h) { for (u32 i = 0; i < nb; i++) if (host_of(bonds[i]) == h) return i; return -1; }
static void stack_pair(int h) { int i = find(h); if (i >= 0) bond_delete(i); if (nb == 4) bond_delete(0); rec(bonds[nb++], h); }

static u8 addr; static u32 directed;
static const u8 STOCK[6] = { 0x7e, 0x55, 0x44, 0x33, 0x22, 0xc0 }; /* a made-up address */
static void start(u32 dpad, int pairing)
{
	u8 dst[6];
	RAW_WORD = dpad; PAIRING = pairing; PA_IN = dpad ? 0xef : 0xff; /* Home held with a direction */
	mh_addr(dst, (u8 *)STOCK, 6);
	if (memcmp(dst + 1, STOCK + 1, 5)) { printf("upper address bytes changed\n"); exit(1); }
	addr = dst[0];
	directed = mh_count();
	if (directed) { u8 r[64]; bond_load(directed - 1, r); directed = host_of(r) + 1; } /* 1 + the host it goes to */
}
/* who connects in this session, of the hosts in range: one that knows this address and still has its bond */
static int session(const int *in_range)
{
	for (; *in_range >= 0; in_range++) {
		int h = *in_range, i = find(h);
		if (knows[h][addr] && i >= 0) {
			if (reorder) { u8 r[64]; memcpy(r, bonds[i], 64); bond_delete(i); memcpy(bonds[nb++], r, 64); }
			return h;
		}
	}
	return -1;
}
static void pair(int h) { if (PAIRING != 1) exit(1); knows[h][addr] = 1; stack_pair(h); }

#define UP (1u << 9)
#define RIGHT (1u << 6)
#define DOWN (1u << 8)
#define LEFT (1u << 7)
static int fails;
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); fails++; } } while (0)

static void reset(int ro)
{
	memset(FLASH, 0xff, sizeof FLASH); memset(knows, 0, sizeof knows); nb = 0; writes = 0; protect = 0; reorder = ro;
	/* three old hosts, a phone paired at 0x7f, then the Mac at 0x7e (the address it has now) */
	stack_pair(OLD1); stack_pair(OLD2); stack_pair(PHONE); knows[PHONE][0x7f] = 1;
	stack_pair(MAC); knows[MAC][0x7e] = 1;
}

/* A controller whose address was put back by hand after the phone paired: the phone is newest, at another address,
 * so the first start takes it for channel 1's host. Pairing it again on channel 2 sets that right. */
static void handmade(int ro)
{
	int all[] = { MAC, PHONE, -1 };
	memset(FLASH, 0xff, sizeof FLASH); memset(knows, 0, sizeof knows); nb = 0; writes = 0; protect = 0; reorder = ro;
	stack_pair(OLD1); stack_pair(OLD2); stack_pair(MAC); knows[MAC][0x7e] = 1;
	stack_pair(PHONE); knows[PHONE][0x7f] = 1;
	start(0, 0); CHECK(addr == 0x7e); CHECK(directed == 1 + PHONE); CHECK(session(all) == MAC);
	start(RIGHT, 0); CHECK(addr == 0x7f); CHECK(session(all) == PHONE);
	start(RIGHT, 1); CHECK(addr == 0x83); pair(PHONE);  /* the same host pairing again, already the newest */
	start(UP, 0); CHECK(directed == 0); CHECK(session(all) == MAC);
	start(RIGHT, 0); CHECK(directed == (ro ? 0 : 1 + PHONE)); CHECK(session(all) == PHONE);  /* with reorder, the Mac is newest */
	start(UP, 1); pair(TABLET);        /* channel 1's host isn't known: nothing is deleted, and the phone stays */
	CHECK(find(PHONE) >= 0);
	start(RIGHT, 0); CHECK(session(all) == PHONE);
}

static void scenario(int ro)
{
	int all[] = { MAC, PHONE, SWITCH, PC, TV, TABLET, -1 };
	reset(ro);
	start(0, 0);                       /* first start with the patch: channel 1 is the address it had */
	CHECK(addr == 0x7e);
	CHECK(session(all) == MAC);
	{ int w = writes; start(0, 0); CHECK(writes == w); } /* nothing changed: no flash write */
	start(RIGHT, 0);                   /* channel 2 is 0x7f, where the phone is already paired */
	CHECK(addr == 0x7f); CHECK(directed == 0);
	CHECK(session(all) == PHONE);
	start(UP, 0);                      /* channel 1 again: the Mac, without pairing */
	CHECK(addr == 0x7e);
	CHECK(session(all) == MAC);
	start(DOWN, 0); CHECK(addr == 0x80);
	CHECK(session(all) == -1);         /* nobody knows channel 3 yet */
	start(0, 1); CHECK(addr == 0x84);  /* pair key on channel 3: a new address for it only */
	pair(SWITCH);
	start(0, 0); CHECK(addr == 0x84); CHECK(directed == 1 + SWITCH); /* the stack's newest is this channel's host */
	CHECK(session(all) == SWITCH);
	start(LEFT, 1); CHECK(addr == 0x81 + 4); /* D-pad on a pairing start: that channel is the one paired again */
	pair(PC);
	CHECK(nb == 4);
	start(LEFT, 0); CHECK(session(all) == PC);
	start(UP, 0); CHECK(session(all) == MAC);
	start(RIGHT, 0); CHECK(session(all) == PHONE);
	start(DOWN, 0); CHECK(session(all) == SWITCH);
	start(UP, 0); CHECK(session(all) == MAC);  /* a start per channel, so each host is known (with or without reorder) */
	/* four live channels; pairing channel 3 again with the TV must drop the Switch's record and nobody else's */
	start(DOWN, 1); pair(TV);
	CHECK(find(SWITCH) < 0);
	CHECK(find(MAC) >= 0 && find(PHONE) >= 0 && find(PC) >= 0 && find(TV) >= 0);
	start(DOWN, 0); CHECK(session(all) == TV);
	start(UP, 0); CHECK(session(all) == MAC);
	start(RIGHT, 0); CHECK(session(all) == PHONE);
	start(LEFT, 0); CHECK(session(all) == PC);
	/* sessions with nobody in range change nothing */
	int none[] = { -1 };
	start(UP, 0); session(none); start(RIGHT, 0); session(none);
	start(DOWN, 1); pair(SWITCH);      /* the TV's record goes, the others stay */
	CHECK(find(TV) < 0 && find(MAC) >= 0 && find(PHONE) >= 0 && find(PC) >= 0);
	start(UP, 0); CHECK(session(all) == MAC);
	/* channel 1's host is known from the first start: pairing channel 1 again drops the Mac's record only */
	start(UP, 1); CHECK(addr == 0x7e + 4); pair(TABLET);
	CHECK(find(MAC) < 0 && find(PHONE) >= 0 && find(PC) >= 0 && find(SWITCH) >= 0 && find(TABLET) >= 0);
	start(0, 0); CHECK(session(all) == TABLET);
	start(RIGHT, 0); CHECK(session(all) == PHONE);
	start(UP, 0); CHECK(addr == 0x82); CHECK(session(all) == TABLET);
	/* the newest host pairs again on another channel: it moves there */
	start(LEFT, 0); session(all); start(LEFT, 1); pair(PC); start(DOWN, 1); pair(PC);
	start(DOWN, 0); CHECK(directed == 1 + PC); CHECK(session(all) == PC);
	start(LEFT, 0); CHECK(directed == 0);   /* (the model has no keys, so the PC would still connect here) */
	session(all);
	start(UP, 0); CHECK(session(all) == TABLET);
	/* a restart with a direction held but not Home keeps the channel */
	RAW_WORD = RIGHT; PA_IN = 0xff; PAIRING = 0; { u8 dst[6]; mh_addr(dst, (u8 *)STOCK, 6); CHECK(dst[0] == 0x82); mh_count(); }
	/* a write the flash refuses until unlocked is retried after unlocking */
	protect = 1; start(RIGHT, 0); CHECK(protect == 0); CHECK(addr == 0x7f);
	start(0, 0); CHECK(addr == 0x7f);  /* and it was kept */
	/* a damaged record starts over from the current address, channel 1 */
	FLASH[20] ^= 1; start(0, 0); CHECK(addr == 0x7e);
}

int main(void)
{
	scenario(0);
	scenario(1);
	handmade(0);
	handmade(1);
	printf(fails ? "%d failed\n" : "ok\n", fails);
	return fails != 0;
}
