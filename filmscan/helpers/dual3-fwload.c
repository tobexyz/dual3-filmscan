/*
 * dual3-fwload - upload the firmware to a Minolta Dimage Scan Dual III
 * (USB 0686:400d). NOT part of the SANE backend; built and run by
 * filmscan (filmscan/device.py). Untested on hardware.
 *
 * The unit has no firmware after power-on and answers TEST UNIT READY with
 * sense 80/02 until one is uploaded. This tool follows the sequence of the
 * vendor software as seen in a usbmon capture (docs/dual3-vuescan-usbmon-analysis.md in tobexyz/sane-backend-dual3):
 *   1. READ 0x90 (8 bytes), byte 0 != 0 means "firmware wanted"
 *   2. SEND 0x90: the 47900 byte image followed by the 32 bit little endian
 *      sum of its bytes (47904 bytes in total)
 *   3. TEST UNIT READY for up to 20 s (80/02 is expected while it boots)
 *   4. SEND 0x92 with 8 zero bytes
 *   5. TEST UNIT READY for up to 60 s until the unit is ready
 * The firmware file is not modified: a 47900 byte file gets the checksum
 * appended, a 47904 byte file must already carry the right one.
 * Nothing is repeated. The USB framing is the one of the avision backend.
 *
 * Build: gcc -Wall -O2 -o dual3-fwload tools/dual3-fwload.c \
 *            $(pkg-config --cflags --libs libusb-1.0)
 * Use:   ./dual3-fwload [--force] DS_Dual3.BIN
 *        --force uploads even if the unit does not ask for a firmware.
 */
#include <libusb.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define VID 0x0686
#define PID 0x400d
#define IMAGE_SIZE 47900
#define TIMEOUT_MS 30000

static libusb_device_handle *h;
static unsigned char ep_out, ep_in;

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

/* the file as it is sent: 47904 bytes. NULL on error. */
static unsigned char *load_firmware(const char *path, int *send_len)
{
  FILE *f = fopen(path, "rb");
  if (!f) {
    perror(path);
    return NULL;
  }
  unsigned char *buf = malloc(IMAGE_SIZE + 8);
  size_t n = buf ? fread(buf, 1, IMAGE_SIZE + 8, f) : 0;
  fclose(f);
  if (n != IMAGE_SIZE && n != IMAGE_SIZE + 4) {
    fprintf(stderr, "%s: %zu bytes, expected %d (image) or %d (image with "
	    "checksum)\n", path, n, IMAGE_SIZE, IMAGE_SIZE + 4);
    free(buf);
    return NULL;
  }
  uint32_t sum = 0;
  for (int i = 0; i < IMAGE_SIZE; i++)
    sum += buf[i];
  unsigned char tail[4] = {sum & 0xff, (sum >> 8) & 0xff, (sum >> 16) & 0xff,
			   (sum >> 24) & 0xff};
  if (n == IMAGE_SIZE)
    memcpy(buf + IMAGE_SIZE, tail, 4);
  else if (memcmp(buf + IMAGE_SIZE, tail, 4) != 0) {
    fprintf(stderr, "%s: the 4 byte checksum at the end does not match\n",
	    path);
    free(buf);
    return NULL;
  }
  *send_len = IMAGE_SIZE + 4;
  return buf;
}

int main(int argc, char **argv)
{
  setvbuf(stdout, NULL, _IOLBF, 0); /* the GUI reads the output line by line */
  int force = 0;
  const char *path = NULL;

  for (int i = 1; i < argc; i++) {
    if (!strcmp(argv[i], "--force"))
      force = 1;
    else if (!path && argv[i][0] != '-')
      path = argv[i];
    else
      path = NULL, i = argc;
  }
  if (!path) {
    fprintf(stderr, "usage: %s [--force] firmware-file\n", argv[0]);
    return 2;
  }

  int len;
  unsigned char *fw = load_firmware(path, &len);
  if (!fw)
    return 2;

  if (libusb_init(NULL)) {
    fprintf(stderr, "libusb_init failed\n");
    return 1;
  }
  h = libusb_open_device_with_vid_pid(NULL, VID, PID);
  if (!h) {
    fprintf(stderr, "scanner 0686:400d not found (or no permission)\n");
    return 1;
  }
  libusb_set_auto_detach_kernel_driver(h, 1);
  if (libusb_claim_interface(h, 0) || find_endpoints()) {
    fprintf(stderr, "cannot claim interface 0 (is scanimage or saned running?)\n");
    return 1;
  }

  int rc = 1;
  unsigned char status[8] = {0}, read90[10] = {0x28, 0, 0x90, 0, 0x0a, 0x0d, 0, 0, 8, 0};
  int st = scsi_cmd(read90, 10, status, sizeof status, NULL, 0, NULL);
  if (st != 0) {
    fprintf(stderr, "reading the firmware status failed (status %d)\n", st);
    goto out;
  }
  printf("firmware status: %02x %02x %02x %02x ...\n", status[0], status[1],
	 status[2], status[3]);
  if (status[0] != 0 && !force) {
    /* the flag stays 1 on a unit that works (hardware test), so only a
       unit that is not ready needs the firmware */
    unsigned char tur[10] = {0}, sense[22] = {0};
    if (scsi_cmd(tur, 10, NULL, 0, NULL, 0, sense) == 0) {
      printf("the firmware status is %02x, but the scanner is ready: nothing to do "
	     "(--force uploads anyway)\n", status[0]);
      rc = 0;
      goto out;
    }
  }
  if (status[0] == 0 && !force) {
    printf("the scanner does not ask for a firmware: nothing to do "
	   "(--force uploads anyway)\n");
    rc = 0;
    goto out;
  }

  printf("uploading %d bytes ...\n", len);
  unsigned char send90[10] = {0x2a, 0, 0x90, 0, 0, 0, (len >> 16) & 0xff,
			      (len >> 8) & 0xff, len & 0xff, 0};
  st = scsi_cmd(send90, 10, NULL, 0, fw, len, NULL);
  if (st != 0) {
    fprintf(stderr, "firmware upload failed (status %d)\n", st);
    goto out;
  }
  printf("upload done, waiting for the scanner to boot ...\n");
  wait_ready(20, "boot");  /* 80/02 for about 10 s is normal */

  unsigned char zero[8] = {0};
  unsigned char send92[10] = {0x2a, 0, 0x92, 0, 0, 0, 0, 0, 8, 0};
  st = scsi_cmd(send92, 10, NULL, 0, zero, sizeof zero, NULL);
  if (st != 0) {
    fprintf(stderr, "init command (0x92) failed (status %d)\n", st);
    goto out;
  }
  if (wait_ready(60, "init") == 0) {
    printf("the scanner is ready\n");
    rc = 0;
  } else
    fprintf(stderr, "the scanner did not become ready\n");

out:
  free(fw);
  libusb_release_interface(h, 0);
  libusb_close(h);
  libusb_exit(NULL);
  return rc;
}
