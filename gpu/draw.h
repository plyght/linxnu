#pragma once

enum { WIDTH = 96, HEIGHT = 64, COUNT = 3, BYTES = WIDTH * HEIGHT * 4, RENDERER = 256 };

int linux_draw(unsigned char *, char *);
