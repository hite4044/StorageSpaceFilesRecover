# StorageSpaceFilesRecover

> Recover deleted files from Storage Space

Hello, I'm hite404.
A few days ago, I accidently deleted my files which are storage in a Parity Windows Storage Pool.
So I use AI to write code recover it, most of the algorithm is thinking by myself.

## About Recover

Most recoveries algorithm are based on file content.

**A group of data (1GiB) only can be recovered when at least one file in this group can be `indentified` and `analyzed`.**

More file type is not implemented now.

Only support `5 column`'s `Parity` Storage Space now.

### Files can be `indentified`

- mkv (Matroska Container)
- mp4 (MPEG-4)
- jpg
- dng (Camera RAW Image)
- par2 (Parchive 2 File)

### Files can be `analyzed`

- mkv (Matroska Container)
- mp4 (MPEG-4)

This respository helped me & AI: \
[KimVegetable/StorageSpaceReconstructor](https://github.com/KimVegetable/StorageSpaceReconstructor)

## Using this project

I strongly recommend use AI to use this project, because this project has **NO DOCUMENT, NO GUI, NO ENGLISH COMMENT**.

This project is in a mess now, if you want to make changes, I'm surely supported.

Here are some Chinese task info about the project's improvement in [docs](docs).

## Storage System Structure (5 columns' Parity)

- Files: null
- NTFS + Partition: Each file stored in some NTFS Cluster.
- Virtual Disk: The entire disk is split into 1GiB groups. 1 group(1GiB) = 1024 line(1MiB).
- Physical Disk: Each disk is split into 256MiB slabs. 1 slab(256MiB) = 1024 block(256KiB).

## When a file was stored

We set the NTFS Cluster Size to 1MB, and the Partition Start Offset to 0, so that NTFS Cluster won't be splited.

### NTFS File System

File is splited into 1MiB blocks, and the file system tried to write 1MiB data into Physical Disk with a specific disk
offset.

### Virtual Disk

`1 MiB block is splited into 4 blocks(256KiB)`. Four block is one line,  on its position in the group, it gets a
line number(0-1023).

Four block would be `XOR` to get a new `verification block(256KiB)`.

And then, all the `blocks (4x256KiB + 1x256KiB) would be scrolled`, based on its line number.

After scrolling, we put the `5 blocks into 5 group-specific slabs`, and write them into Physical Disk.

Virtual Disk has a record called `type4`, to manage whick group mapped to which five slabs and their order.

### Physical Disk

Nothing

## What did this project do?

### Way 1

Because the `type4` is released when files are deleted, but maybe some deleted files are stored in a group that still
have files undeleted.
So we can only recover these lucky files with simple process, just find the group, slab, and read data from slab.

### Way 2

Most of the groups' type4 record was missing, so the tool `read ALL slabs' specific blocks(256KiB)`, and summarize the
blocks `into uint64 numbers` with Linear Hash.

And use K-Means to `mean these numbers into different slab groups` (5 numbers in a slab group, XOR=0), this can be
calculated with GPU which is faster(15min. for 15k numbers).

Now we have to find which slab group(5x256MiB) mapped to which group(1GiB). We turned back to deleted files, `with NTFS's
MFT`, we could know its `LCN(NTFS Cluster Number)` and `file type`(with filename), and then we can `calculate its line number
in a group`.

We read all the physical disk, and build a map for the file head's type found in blocks'(256MiB) head. SO, if a specific
`block's position(0-1023) and file type equals to a file`, the relation of slab group(5x256MiB) and group(1GiB) can
be found.

But now we still don't know the order of the five slab in a group. But luckly, we can use `file content analysis` to solve
it.

Here are the analysis method we have now:

- mkv (Matroska Container): `Timestamp` in `Cluster` and `Simple Block`.
- hevc (High Efficiency Video Coding) video stream: `au_cpb_removal_delay_minus1` in NAL frame `NAL_SEI_PREFIX`, `POC`
  in normal NAL frame.
- jpeg: Can't decode sucessfully when order wrong (Might be implemented?)

If some big files store across more than one group(1GiB), the program would also `search nearby slab groups(5x256MiB)`
with content analysis.

And there's also a tool in this project to extract hevc stream from an end-missing mp4 (Only support specialfic
resolution, need to be updated)

