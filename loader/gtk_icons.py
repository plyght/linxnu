import hashlib

from egl_client import export, symbols

GTK = "libgtk-3.so.0"
PIXBUF = "libgdk_pixbuf-2.0.so.0"
ICONS = "459a3137b825a975e37e2ef13a20ac4ddfbc3d3769459b5ef5c97eeee4d073d3"
FUNCTIONS = {
    GTK: ("gtk_icon_theme_new", "gtk_icon_theme_set_search_path"),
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
    entries = ((pixbuf, "gdk_pixbuf_new_from_resource", 0xa9bd7bfd, "_lx_gtk_icon", "_lx_gtk_original"),
               (gtk, "gtk_icon_theme_load_icon_for_scale", 0xa9bc7bfd, "_lx_gtk_theme", "_lx_gtk_theme_original"))
    sites = []
    for image, function, op, target, original in entries:
        addresses = [addr for name, defined, addr in symbols(image) if defined and name == function]
        if len(addresses) != 1:
            return False
        pc, = addresses
        if not 0 < pc < image.rx[5] - 4 or pc in image.refs or image.at("I", pc)[0] != op:
            return False
        sites.append((image, pc, op, target, original))
    for library, names in FUNCTIONS.items():
        export(images[library], {name: name for name in names})
    for name, address in (("begin", section[3]), ("end", section[3] + section[5])):
        label = "_lx_gtk_icons_" + name
        gtk.labels.setdefault(address, []).extend([".globl " + label, label + ":"])
    for image, pc, op, target, original in sites:
        image.adapt_site(pc, [image.page(16, target), "add x16,x16," + image.low(target), "br x16",
                              ".globl " + original, original + ":", f".long {op:#x}"])
    return True
