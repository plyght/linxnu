#include <linux/bio.h>
#include <linux/blkdev.h>
#include <linux/highmem.h>
#include <linux/init.h>

extern unsigned long linxnu_volume_bytes(void);
extern int linxnu_volume_read(unsigned long offset, void *dst, unsigned long length);

#ifdef LINXNU_DURABILITY
extern int linxnu_volume_writable(void);
extern int linxnu_volume_write(unsigned long offset, const void *src, unsigned long length);
extern int linxnu_volume_sync(void);

static int volume_read_only(struct block_device *bdev, bool ro)
{
    if (!ro && !linxnu_volume_writable())
        return -EROFS;
    set_disk_ro(bdev->bd_disk, ro);
    return 0;
}
#endif

static void volume_submit(struct bio *bio)
{
    struct bvec_iter iter;
    struct bio_vec vec;
    sector_t sector = bio->bi_iter.bi_sector;
    unsigned long bytes = linxnu_volume_bytes();
    unsigned long offset;
    bool write = false;

#ifdef LINXNU_DURABILITY
    write = bio_op(bio) == REQ_OP_WRITE;
    if (bio_op(bio) == REQ_OP_FLUSH ||
        (write && !bio->bi_iter.bi_size && (bio->bi_opf & REQ_PREFLUSH))) {
        if (bio->bi_iter.bi_size || linxnu_volume_sync())
            bio_io_error(bio);
        else
            bio_endio(bio);
        return;
    }
    if (write && (bio->bi_opf & REQ_PREFLUSH) && linxnu_volume_sync()) {
        bio_io_error(bio);
        return;
    }
#endif
    if ((!write && bio_op(bio) != REQ_OP_READ) || sector >= (bytes >> SECTOR_SHIFT)) {
        bio_io_error(bio);
        return;
    }
    offset = sector << SECTOR_SHIFT;
    if (!bio->bi_iter.bi_size || bio->bi_iter.bi_size > bytes - offset) {
        bio_io_error(bio);
        return;
    }
    bio_for_each_segment(vec, bio, iter) {
        void *dst = bvec_kmap_local(&vec);
        int error;

#ifdef LINXNU_DURABILITY
        if (write)
            error = linxnu_volume_write(offset, dst, vec.bv_len);
        else
#endif
            error = linxnu_volume_read(offset, dst, vec.bv_len);
        kunmap_local(dst);
        if (error) {
            bio_io_error(bio);
            return;
        }
        offset += vec.bv_len;
    }
#ifdef LINXNU_DURABILITY
    if (write && (bio->bi_opf & REQ_FUA) && linxnu_volume_sync()) {
        bio_io_error(bio);
        return;
    }
#endif
    bio_endio(bio);
}

static const struct block_device_operations volume_ops = {
    .submit_bio = volume_submit,
#ifdef LINXNU_DURABILITY
    .set_read_only = volume_read_only,
#endif
};

static int __init volume_init(void)
{
    struct queue_limits limits = {
        .logical_block_size = 512,
        .physical_block_size = 4096,
        .features = BLK_FEAT_SYNCHRONOUS,
    };
    struct gendisk *disk;
    int err;
    unsigned long bytes = linxnu_volume_bytes();

#ifdef LINXNU_DURABILITY
    limits.features |= BLK_FEAT_WRITE_CACHE | BLK_FEAT_FUA;
#endif
    if (!bytes)
        return 0;
    if (bytes % 4096)
        return -EINVAL;
    err = register_blkdev(240, "linxnu");
    if (err)
        return err;
    disk = blk_alloc_disk(&limits, NUMA_NO_NODE);
    if (IS_ERR(disk)) {
        err = PTR_ERR(disk);
        goto unregister;
    }
    disk->major = 240;
    disk->minors = 1;
    disk->fops = &volume_ops;
    disk->flags |= GENHD_FL_NO_PART;
    strscpy(disk->disk_name, "linxnu");
    set_capacity(disk, bytes >> SECTOR_SHIFT);
    set_disk_ro(disk, true);
    err = add_disk(disk);
    if (!err)
        return 0;
    put_disk(disk);
unregister:
    unregister_blkdev(240, "linxnu");
    return err;
}

device_initcall(volume_init);
