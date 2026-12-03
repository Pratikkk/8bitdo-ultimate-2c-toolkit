/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Several Bluetooth devices, for the controller's firmware 1.09: four channels, each with its own
 * Bluetooth address. Hold Home and a D-pad direction while turning the controller on to choose one (up 1, right 2, down 3,
 * left 4);
 * the pair key pairs the current channel again and gives it a new address, so only that channel's host loses it.
 *
 * Two calls in stock's Bluetooth init (0xa10c, once per start) come here:
 * - mh_addr, at 0xa118 instead of the copy of the address (0x1040c): it hands the channel's address to the stack.
 *   Stock's own address at 0x76000 still moves on every pairing, but is no longer used, except as the base the first time.
 * - mh_count, at 0xa198 instead of the bond count (0x15ba0), after the bonds are loaded: it notes which host belongs to
 *   which channel, deletes the record of a channel's host when that channel is paired again (otherwise four channels and
 *   one more pairing would push out a live host: the stack keeps four, dropping the oldest), and returns 0 unless the
 *   newest bond is this channel's own host, which skips stock's 10 s of advertising to that host (0xa1b4).
 * State: a CRC-checked record at 0x7b000, blank on stock and referenced by nothing else. See docs/firmware-notes.md.
 * Test: test_multihost.c, run by test.py. Build: build.sh. */
typedef unsigned char u8;
typedef unsigned int u32;

#define SECTOR 0x7b000
#define MAGIC 0x484d3255 /* "U2MH" */
#define ID 15            /* bytes 1-15 of a bond record: the host's address type, address and identity address */
#define NONE 0xff        /* the first byte of an empty identity (the type is 0 or 1) */
#define UP (1u << 9)
#define RIGHT (1u << 6)
#define DOWN (1u << 8)
#define LEFT (1u << 7)
#define HOME 0x10        /* bit 4 of port A's input, clear while Home is held (stock reads it at 0xc8ce) */

struct mh {
	u32 magic;
	u8 base[6];     /* the address at the first start with this code: channel 1, first pairing */
	u8 ch;          /* this channel, 0-3 */
	u8 sess;        /* the channel of the previous start (NONE after the first) */
	u8 gen[4];      /* how many times each channel was paired again */
	u8 host[4][ID]; /* each channel's host, as far as known */
	u8 last[2];     /* the CRC of the newest bond record at the previous start: a pairing changes it, a reconnection doesn't */
	u8 crc[2];      /* of everything above */
};
#define CRC_AT __builtin_offsetof(struct mh, crc)

#ifdef HOST
extern u32 RAW_WORD;
extern u8 PAIRING, PA_IN;
void flash_read(u32 a, u32 n, u8 *d);
void flash_write(u32 a, u32 n, u8 *d);
#else
#define RAW_WORD (*(volatile u32 *)0x84344c) /* the buttons physically pressed, from the scan at 0xa3c2 and 0xa3dc */
#define PAIRING (*(volatile u8 *)0x843428)   /* 1: this start pairs (0xd6d8 set it from the flag at 0x76000+6) */
#define PA_IN (*(volatile u8 *)0x800500)     /* port A's input */
#define flash_write(a, n, d) ((void (*)(u32, u32, u8 *))*(volatile u32 *)0x842e3c)(a, n, d)
#define flash_read(a, n, d) ((void (*)(u32, u32, u8 *))*(volatile u32 *)0x842e50)(a, n, d)
#endif
void flash_unlock(void);                         /* 0xbd00 */
void flash_erase(u32 addr);                      /* 0xfe98 */
u32 stock_crc(u8 *p, u32 n);                     /* 0xaf80 */
void copy(void *dst, const void *src, u32 n);    /* 0x1040c */
u32 differ(const void *a, const void *b, u32 n); /* 0x10394: 0 when equal */
u32 bond_count(void);                            /* 0x15ba0 */
u32 bond_load(u32 i, u8 *rec);                   /* 0x15f4c: the 64-byte record i, 0 the oldest */
void bond_delete(u32 i);                         /* 0x16000: flags record i deleted and drops it from the list */

static u32 load(struct mh *m)
{
	u32 c;

	flash_read(SECTOR, sizeof *m, (u8 *)m);
	c = stock_crc((u8 *)m, CRC_AT);
	return m->magic == MAGIC && m->crc[0] == (u8)c && m->crc[1] == (u8)(c >> 8);
}

static void put(struct mh *m)
{
	flash_erase(SECTOR);
	flash_write(SECTOR, sizeof *m, (u8 *)m);
}

/* The bond writer at 0x7c000 doesn't unlock the flash, so this sector shouldn't need it either; if the write didn't
 * stick, unlock (as stock's settings writers do) and write again. */
static void store(struct mh *m)
{
	struct mh back;
	u32 c = stock_crc((u8 *)m, CRC_AT);

	m->crc[0] = c;
	m->crc[1] = c >> 8;
	put(m);
	if (!load(&back) || differ(&back, m, CRC_AT)) {
		flash_unlock();
		put(m);
	}
}

void mh_addr(u8 *dst, u8 *src, u32 n)
{
	struct mh m;
	u32 w = RAW_WORD, c, i, dirty = 0;

	if (!load(&m)) {
		for (i = 0; i < sizeof m; i++)
			((u8 *)&m)[i] = NONE;
		m.magic = MAGIC;
		copy(m.base, src, 6);
		m.ch = 0;
		for (i = 0; i < 4; i++)
			m.gen[i] = 0;
		dirty = 1;
	}
	/* Home too, so a restart with a direction held (the watchdog, unplugging, the app after a write) keeps the channel */
	c = PA_IN & HOME ? m.ch : w & UP ? 0 : w & RIGHT ? 1 : w & DOWN ? 2 : w & LEFT ? 3 : m.ch;
	if (c != m.ch) {
		m.ch = c;
		dirty = 1;
	}
	if (PAIRING == 1) {
		m.gen[c]++;
		dirty = 1;
	}
	if (dirty)
		store(&m);
	copy(dst, m.base, 6);
	dst[0] += c + 4 * m.gen[c];
}

/* The newest bond's host, and the CRC of its whole record (keys included, so pairing the same host again changes it). */
static u32 newest(u8 *id)
{
	u8 r[64];
	u32 n = bond_count(), i;

	if (n) {
		bond_load(n - 1, r);
		copy(id, r + 1, ID);
		return stock_crc(r, sizeof r) & 0xffff;
	}
	for (i = 0; i < ID; i++)
		id[i] = NONE;
	return 0xffff;
}

/* Pairing the channel again: its previous host's record goes. Not inlined, so it sits beside mh_addr. */
__attribute__((noinline)) static u32 drop(struct mh *m, u8 *id)
{
	u8 r[64];
	u32 n = bond_count(), i;

	for (i = 0; i < n; i++) {
		bond_load(i, r);
		if (!differ(r + 1, m->host[m->ch], ID)) {
			bond_delete(i);
			break;
		}
	}
	m->host[m->ch][0] = NONE;
	return newest(id);
}

u32 mh_count(void)
{
	struct mh m;
	u8 id[ID];
	u32 n, i, f, dirty = 0;

	if (!load(&m))
		return bond_count();
	f = newest(id);
	/* The first start: the newest bond is the host of the address the controller had, now channel 1. */
	if (m.sess == NONE && id[0] != NONE) {
		copy(m.host[0], id, ID);
		dirty = 1;
	}
	/* A host paired during the previous start: it belongs to that channel. */
	else if (m.sess < 4 && id[0] != NONE && (m.last[0] != (u8)f || m.last[1] != (u8)(f >> 8))) {
		for (i = 0; i < 4; i++)
			if (!differ(m.host[i], id, ID))
				m.host[i][0] = NONE;
		copy(m.host[m.sess], id, ID);
		dirty = 1;
	}
	if (PAIRING == 1 && m.host[m.ch][0] != NONE) {
		f = drop(&m, id);
		dirty = 1;
	}
	if (m.last[0] != (u8)f || m.last[1] != (u8)(f >> 8)) {
		m.last[0] = f;
		m.last[1] = f >> 8;
		dirty = 1;
	}
	if (m.sess != m.ch) {
		m.sess = m.ch;
		dirty = 1;
	}
	if (dirty)
		store(&m);
	n = bond_count();
	return n && id[0] != NONE && !differ(id, m.host[m.ch], ID) ? n : 0;
}
