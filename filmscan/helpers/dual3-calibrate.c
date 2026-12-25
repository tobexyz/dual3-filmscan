/*
 * dual3-calibrate - read the dark and white calibration data of a Minolta
 * Dimage Scan Dual III the way VueScan does in a usbmon capture
 * (docs/dual3-vuescan-usbmon-analysis.md in tobexyz/sane-backend-dual3), and print statistics. NOT part
 * of the SANE backend; built and run by filmscan (filmscan/device.py). Untested on hardware.
 *
 * Sequence (all taken from the capture, nothing is sent that VueScan did not
 * send): TEST UNIT READY, READ 0xa0 (lamp), READ 0x70, READ 0x71, SEND 0x92
 * and SEND 0x88 (8 zero bytes each), SET WINDOW (the 70 bytes of the capture:
 * 2820 dpi, 2688 pixels wide, 12 bit color, exposure 100), READ 0x60
 * (calibration format), READ 0x66 (dark), READ 0x62 (white), OBJECT POSITION
 * 2 (go home). The tool never sends calibration data (SEND 0x82): the
 * capture shows none. The film holder must be empty. Nothing is repeated.
 *
 * Data format seen in the capture: 90 lines of 2688 16-bit little endian
 * samples. The sample index modulo 3 shows a clear period-3 pattern (the
 * data looks pixel-interleaved R, G, B); the statistics below group by it.
 * The layout is not proven.
 *
 * Build: gcc -Wall -O2 -o dual3-calibrate tools/dual3-calibrate.c \
 *            $(pkg-config --cflags --libs libusb-1.0)
 * Use:   sudo ./dual3-calibrate [--save PREFIX]
 *        --save writes PREFIX-dark.raw and PREFIX-white.raw
 */
#include <libusb.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define VID 0x0686
#define PID 0x400d
#define TIMEOUT_MS 30000

static libusb_device_handle *h;
static unsigned char ep_out, ep_in;
static unsigned char last_sense[22];

static int bulk_out(const unsigned char *d, int len)
{
  int done = 0, r = libusb_bulk_transfer(h, ep_out, (unsigned char *) d, len,
					 &done, TIMEOUT_MS);
  if (r || done != len) {
    fprintf(stderr, "write failed: %s (%d of %d bytes)\n",
	    libusb_error_name(r), done, len);
    return -1;
  }
  return 0;
}

static int bulk_in(unsigned char *d, int len, int *got)
{
  int r = libusb_bulk_transfer(h, ep_in, d, len, got, TIMEOUT_MS);
  if (r) {
    fprintf(stderr, "read failed: %s\n", libusb_error_name(r));
    return -1;
  }
  return 0;
}

/* One command, avision framing. Returns the status byte (0 good, 2 check,
   8 busy) or -1 on a transfer error. data/data_len: read stage;
   out/out_len: write stage. On status 2 the sense bytes are returned. */
static int scsi_cmd(const unsigned char *cdb, int cdb_len,
		    unsigned char *data, int data_len,
		    const unsigned char *out, int out_len,
		    unsigned char *sense)
{
  unsigned char cmd[10] = {0}, st = 0xff;
  int got = 0;

  memcpy(cmd, cdb, cdb_len);
  if (bulk_out(cmd, sizeof cmd))
    return -1;
  /* write stage in chunks of at most 16 KiB */
  for (int i = 0; i < out_len; ) {
    int n = out_len - i > 16384 ? 16384 : out_len - i;
    if (bulk_out(out + i, n))
      return -1;
    i += n;
  }
  if (data_len > 0) {
    if (bulk_in(data, data_len, &got))
      return -1;
    if (got == 1 && data_len > 1) { /* the status byte arrived instead of data */
      st = data[0];
      goto have_status;
    }
  }
  if (bulk_in(&st, 1, &got) || got != 1)
    return -1;
have_status:
  if (st == 0x02) {
    unsigned char rs[10] = {0x03, 0, 0, 0, 22, 0, 0, 0, 0, 0}, s[22] = {0};
    unsigned char st2 = 0xff;
    if (bulk_out(rs, sizeof rs) || bulk_in(s, sizeof s, &got))
      return st;
    bulk_in(&st2, 1, &got);
    memcpy(last_sense, s, sizeof s);
    if (sense)
      memcpy(sense, s, sizeof s);
  }
  return st;
}

/* TEST UNIT READY once a second, up to tries times. 0 when ready. */
static int wait_ready(int tries, const char *what)
{
  unsigned char tur[6] = {0}, sense[22] = {0};

  for (int i = 0; i < tries; i++) {
    memset(sense, 0, sizeof sense);
    int st = scsi_cmd(tur, 6, NULL, 0, NULL, 0, sense);
    if (st == 0) {
      printf("%s: ready after %d s\n", what, i);
      return 0;
    }
    if (st == 2 && i % 5 == 0)
      printf("%s: %d s, sense key %d, 0x%02x/0x%02x\n", what, i,
	     sense[2] & 0xf, sense[12], sense[13]);
    sleep(1);
  }
  printf("%s: not ready after %d s\n", what, tries);
  return -1;
}

static int find_endpoints(void)
{
  struct libusb_config_descriptor *cfg;
  int fin = 0, fout = 0;

  if (libusb_get_active_config_descriptor(libusb_get_device(h), &cfg))
    return -1;
  const struct libusb_interface_descriptor *ifd = &cfg->interface[0].altsetting[0];
  for (int i = 0; i < ifd->bNumEndpoints; i++) {
    const struct libusb_endpoint_descriptor *e = &ifd->endpoint[i];
    if ((e->bmAttributes & 3) != LIBUSB_TRANSFER_TYPE_BULK)
      continue;
    if ((e->bEndpointAddress & 0x80) && !fin) {
      ep_in = e->bEndpointAddress;
      fin = 1;
    } else if (!(e->bEndpointAddress & 0x80) && !fout) {
      ep_out = e->bEndpointAddress;
      fout = 1;
    }
  }
  libusb_free_config_descriptor(cfg);
  return (fin && fout) ? 0 : -1;
}


#define READ_SIZE 483840 /* 2688 * 90 lines * 2 bytes, CDB length 0x076200 */
#define PIXELS 2688
#define LINES 90

static const unsigned char window_data[70] = {
  0x00,0x00,0x00,0x00,0x00,0x00,0x0b,0x33,0x00,0x00,0x0b,0x04,0x0b,0x04,0x00,0x00,
  0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x04,0x78,0x00,0x00,0x00,0x04,0x80,0x80,
  0x80,0x05,0x0c,0x00,0x7f,0x03,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00,
  0xff,0x14,0x60,0xff,0x00,0x3f,0x00,0x00,0x01,0x00,0x00,0x00,0x64,0x00,0x64,0x00,
  0x64,0x00,0x00,0x00,0x00,0x00 };

/* print the result of one command; on failure say what the unit reported */
static int report(const char *what, int st)
{
  if (st == 0) {
    printf("%s: ok\n", what);
    return 0;
  }
  if (st < 0)
    printf("%s: USB transfer failed\n", what);
  else if (st == 2)
    printf("%s: check condition, sense key %d, ASC/ASCQ 0x%02x/0x%02x%s\n",
	   what, last_sense[2] & 0xf, last_sense[12], last_sense[13],
	   (last_sense[12] == 0x80 && last_sense[13] == 0x02)
	   ? " (unit not ready: firmware wanted or still booting, see the usbmon analysis in sane-backend-dual3)" : "");
  else if (st == 8)
    printf("%s: unit busy\n", what);
  else
    printf("%s: unknown status 0x%02x\n", what, st);
  return st;
}

static int do_read(const char *name, unsigned char type, int len,
		   unsigned char *buf)
{
  unsigned char cdb[10] = {0x28, 0, type, 0, 0x0a, 0x0d, (len >> 16) & 0xff,
			   (len >> 8) & 0xff, len & 0xff, 0};
  int st = scsi_cmd(cdb, 10, buf, len, NULL, 0, NULL);
  char what[64];
  snprintf(what, sizeof what, "READ 0x%02x (%s)", type, name);
  return report(what, st);
}

/* READ 0xa0 returns one data byte: 0 off, 1 on, 2 warming up, 3 needs a
   warm-up test, 4 light check error, 5 backlight on (names of the avision
   backend). The vendor polls it for up to 120 s while it is 2 or 3. */
static int wait_lamp(unsigned char *buf)
{
  static const char *name[] = {"off", "on", "warming up", "needs warm-up test",
			       "light check error", "backlight on"};
  for (int i = 0; i < 120; i++) {
    unsigned char cdb[10] = {0x28, 0, 0xa0, 0, 0x0a, 0x0d, 0, 0, 1, 0};
    int st = scsi_cmd(cdb, 10, buf, 1, NULL, 0, NULL);
    if (report("READ 0xa0 (lamp)", st))
      return st ? st : -1;
    printf("  lamp: %d (%s)\n", buf[0], buf[0] < 6 ? name[buf[0]] : "unknown");
    if (buf[0] == 2 || buf[0] == 3) {
      sleep(1);
      continue;
    }
    if (buf[0] == 1 || buf[0] == 5)
      return 0;
    fprintf(stderr, "the lamp reports an error (%d)\n", buf[0]);
    return -1;
  }
  fprintf(stderr, "the lamp is still warming up after 120 s\n");
  return -1;
}

static int do_send8(unsigned char type)
{
  unsigned char zero[8] = {0};
  unsigned char cdb[10] = {0x2a, 0, type, 0, 0, 0, 0, 0, 8, 0};
  int st = scsi_cmd(cdb, 10, NULL, 0, zero, sizeof zero, NULL);
  char what[64];
  snprintf(what, sizeof what, "SEND 0x%02x (8 zero bytes)", type);
  return report(what, st);
}

static void stats(const char *name, const unsigned char *b, const char *save)
{
  double sum[3] = {0}; unsigned mn[3] = {65535, 65535, 65535}, mx[3] = {0};
  for (int l = 0; l < LINES; l++)
    for (int p = 0; p < PIXELS; p++) {
      unsigned v = b[(l * PIXELS + p) * 2] | (b[(l * PIXELS + p) * 2 + 1] << 8);
      int c = p % 3;
      sum[c] += v;
      if (v < mn[c]) mn[c] = v;
      if (v > mx[c]) mx[c] = v;
    }
  printf("%s: mean ch0 %.0f ch1 %.0f ch2 %.0f (sample index mod 3), min %u/%u/%u, max %u/%u/%u\n", name,
	 sum[0] / (LINES * PIXELS / 3), sum[1] / (LINES * PIXELS / 3),
	 sum[2] / (LINES * PIXELS / 3),
	 mn[0], mn[1], mn[2], mx[0], mx[1], mx[2]);
  if (save) {
    FILE *f = fopen(save, "wb");
    if (f) { fwrite(b, 1, READ_SIZE, f); fclose(f); printf("saved %s\n", save); }
  }
}

int main(int argc, char **argv)
{
  setvbuf(stdout, NULL, _IOLBF, 0); /* the GUI reads the output line by line */
  const char *prefix = NULL;
  char dark_name[512], white_name[512];

  if (argc == 3 && !strcmp(argv[1], "--save"))
    prefix = argv[2];
  else if (argc != 1) {
    fprintf(stderr, "usage: %s [--save PREFIX]\n", argv[0]);
    return 2;
  }
  if (libusb_init(NULL)) return 1;
  h = libusb_open_device_with_vid_pid(NULL, VID, PID);
  if (!h) { fprintf(stderr, "scanner 0686:400d not found (or no permission)\n"); return 1; }
  libusb_set_auto_detach_kernel_driver(h, 1);
  if (libusb_claim_interface(h, 0) || find_endpoints()) {
    fprintf(stderr, "cannot claim interface 0 (is scanimage or saned running?)\n");
    return 1;
  }

  int rc = 1;
  unsigned char tur[6] = {0}, hold[8] = {0}, fmt[32] = {0}, small[16];
  unsigned char *big = malloc(2770), *dark = malloc(READ_SIZE), *white = malloc(READ_SIZE);
  if (!big || !dark || !white) return 1;

  if (scsi_cmd(tur, 6, NULL, 0, NULL, 0, NULL) != 0) {
    fprintf(stderr, "the scanner is not ready (TEST UNIT READY failed)\n");
    goto out;
  }
  if (do_read("holder", 0x87, 8, hold)) goto out;
  if (hold[0] != 0xff) {
    fprintf(stderr, "a film holder is inserted (type 0x%02x): "
	    "remove it, the calibration is read without film\n", hold[0]);
    goto out;
  }
  if (wait_lamp(small)) goto out;
  if (do_read("0x70", 0x70, 16, small) ||
      do_read("0x71", 0x71, 2770, big) || do_send8(0x92) || do_send8(0x88))
    goto out;
  unsigned char setwin[10] = {0x24, 0, 0, 0, 0, 0, 0, 0, 70, 0};
  int st = scsi_cmd(setwin, 10, NULL, 0, window_data, sizeof window_data, NULL);
  if (report("SET WINDOW", st)) goto out;
  if (do_read("calibration format", 0x60, 32, fmt)) goto out;
  printf("  pixels %d, bytes/channel %d, lines %d, flags 0x%02x, gains %d %d %d\n",
	 fmt[0] << 8 | fmt[1], fmt[2], fmt[3], fmt[4], fmt[6], fmt[7], fmt[8]);
  if (do_read("dark", 0x66, READ_SIZE, dark)) goto out;
  if (do_read("white", 0x62, READ_SIZE, white)) goto out;

  snprintf(dark_name, sizeof dark_name, "%s-dark.raw", prefix ? prefix : "x");
  snprintf(white_name, sizeof white_name, "%s-white.raw", prefix ? prefix : "x");
  stats("dark", dark, prefix ? dark_name : NULL);
  stats("white", white, prefix ? white_name : NULL);

  unsigned char home[10] = {0x31, 2, 0};
  printf("OBJECT POSITION 2 (go home): status %d\n", scsi_cmd(home, 10, NULL, 0, NULL, 0, NULL));
  wait_ready(30, "home");
  /* does the unit still want a calibration after we only read the data? */
  if (!do_read("calibration format again", 0x60, 32, fmt))
    printf("  flags now 0x%02x (0x01 = calibration wanted, 0x02 = the scan does it)\n", fmt[4]);
  rc = 0;
out:
  free(big); free(dark); free(white);
  libusb_release_interface(h, 0);
  libusb_close(h);
  libusb_exit(NULL);
  return rc;
}
