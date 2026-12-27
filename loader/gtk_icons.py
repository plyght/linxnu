import hashlib

from egl_client import export, symbols

GTK = "libgtk-3.so.0"
PIXBUF = "libgdk_pixbuf-2.0.so.0"
ICONS = "459a3137b825a975e37e2ef13a20ac4ddfbc3d3769459b5ef5c97eeee4d073d3"
FUNCTIONS = {
    PIXBUF: ("gdk_pixbuf_new", "gdk_pixbuf_get_pixels_with_length", "gdk_pixbuf_get_rowstride"),
    "libgio-2.0.so.0": ("g_resources_lookup_data",),
    "libglib-2.0.so.0": ("g_bytes_unref", "g_bytes_get_data"),
    "libgobject-2.0.so.0": ("g_object_unref",),
    "libpng16.so.16": ("png_image_begin_read_from_memory", "png_image_finish_read", "png_image_free"),
}


def prepare(objects, programs):
    graphs = [{objects[i].elf.name for i in record[4:4 + record[0]]} for record in programs]
    users = [graph for graph in graphs if GTK in graph]
    if not users or any(not FUNCTIONS.keys() <= graph for graph in users):
        return False
    images = {obj.elf.name: obj for obj in objects}
    gtk = images[GTK]
    section = gtk.sections.get(".gresource.gtk")
    if not section or section[3] != section[4] or section[3] + section[5] > gtk.rx[5]:
        return False
    if hashlib.sha256(gtk.read(section)).hexdigest() != ICONS:
        return False
    pixbuf = images[PIXBUF]
    sites = [addr for name, defined, addr in symbols(pixbuf) if defined and name == "gdk_pixbuf_new_from_resource"]
    if len(sites) != 1:
        return False
    pc = sites[0]
    if not 0 < pc < pixbuf.rx[5] - 4 or pc in pixbuf.refs or pixbuf.at("I", pc)[0] != 0xa9bd7bfd:
        return False
    for library, names in FUNCTIONS.items():
        export(images[library], {name: name for name in names})
    for name, address in (("begin", section[3]), ("end", section[3] + section[5])):
        label = "_lx_gtk_icons_" + name
        gtk.labels.setdefault(address, []).extend([".globl " + label, label + ":"])
    target = "_lx_gtk_icon"
    pixbuf.adapt_site(pc, [pixbuf.page(16, target), "add x16,x16," + pixbuf.low(target), "br x16",
                           ".globl _lx_gtk_original", "_lx_gtk_original:", ".long 0xa9bd7bfd"])
    return True
