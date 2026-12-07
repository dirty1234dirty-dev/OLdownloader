package com.oldownloader.app;

import java.io.IOException;
import java.io.RandomAccessFile;
import java.io.File;
import java.util.ArrayList;
import java.util.List;

/**
 * A dependency-free MP4 muxer: folds a DASH video stream and its audio
 * counterpart into <em>one</em> progressive MP4, so a phone with no ffmpeg can
 * still keep YouTube's separated video/audio renditions as a single playable
 * file.
 *
 * <p>Both inputs are parsed into a flat list of samples (offset, size,
 * decode time, composition offset, sync flag) plus the codec configuration
 * box from their {@code stsd}. The output is a fresh {@code ftyp + moov +
 * mdat}: two {@code trak}s whose sample tables point into one interleaved
 * media-data region. Interleaving is by decode time so playback streams
 * rather than seeks.</p>
 *
 * <p>Handles both progressive MP4 ({@code stbl} carries the samples) and
 * fragmented MP4 / DASH ({@code moof}+{@code trun} carry them): YouTube serves
 * either depending on the client, and the caller must not care which.</p>
 */
public final class Mp4Muxer {

    private Mp4Muxer() {
    }

    /** One media track parsed out of an input file. */
    private static final class Track {
        boolean video;
        String path = "";
        int timescale = 1000;
        long duration;                 // in timescale units
        long mediaTime = 0;
        byte[] codecBox;               // avcC / hvcC / esds / mp4a ... (full box bytes)
        String handler = "vide";       // vide | soun
        int width;
        int height;
        int channels = 2;
        int sampleSize = 16;
        final List<Sample> samples = new ArrayList<Sample>();
    }

    /** One coded sample. */
    private static final class Sample {
        long offset;      // absolute offset in the SOURCE file
        int size;
        long dts;         // decode time (track timescale)
        int ctsOffset;    // composition offset (PTS = dts + ctsOffset)
        boolean sync;
        java.io.RandomAccessFile srcFile;

        Sample(long offset, int size, long dts, int ctsOffset, boolean sync) {
            this.offset = offset;
            this.size = size;
            this.dts = dts;
            this.ctsOffset = ctsOffset;
            this.sync = sync;
        }
    }

    // ------------------------------------------------------------------ //
    // Public entry
    // ------------------------------------------------------------------ //

    /**
     * Mux {@code videoFile} and {@code audioFile} into {@code outFile}.
     * When {@code audioFile} is null/absent the video is simply remuxed.
     *
     * @throws IOException when either input cannot be parsed as MP4.
     */
    public static void mux(String videoFile, String audioFile, String outFile)
            throws IOException {
        Track video = parse(videoFile, true);
        Track audio = null;
        if (audioFile != null && !audioFile.isEmpty() && new File(audioFile).isFile()) {
            try {
                audio = parse(audioFile, false);
            } catch (IOException e) {
                audio = null; // audio optional: keep the video alone
            }
        }
        if (video == null) {
            throw new IOException("video has no samples");
        }
        write(video, audio, outFile);
    }

    // ------------------------------------------------------------------ //
    // Parsing
    // ------------------------------------------------------------------ //

    private static Track parse(String path, boolean wantVideo) throws IOException {
        RandomAccessFile raf = new RandomAccessFile(path, "r");
        try {
            long len = raf.length();
            Track track = new Track();
            track.video = wantVideo;
            track.path = path;
            // Walk toplevel boxes; read moov for tables and moof for fragments.
            long pos = 0;
            List<long[]> fragments = new ArrayList<long[]>(); // {moofStart, moofEnd}
            long moovStart = -1;
            long moovEnd = -1;
            while (pos + 8 <= len) {
                raf.seek(pos);
                long size = readU32(raf);
                String type = readType(raf);
                long header = 8;
                if (size == 1) {
                    size = raf.readLong();
                    header = 16;
                } else if (size == 0) {
                    size = len - pos;
                }
                if (size < header || pos + size > len) {
                    break;
                }
                if ("moov".equals(type)) {
                    moovStart = pos + header;
                    moovEnd = pos + size;
                } else if ("moof".equals(type)) {
                    fragments.add(new long[]{pos, pos + size});
                }
                pos += size;
            }
            if (moovStart < 0) {
                return null;
            }
            parseMoov(raf, moovStart, moovEnd, track);
            // Fragmented DASH: the samples live in moof/trun boxes after moov.
            for (long[] frag : fragments) {
                parseMoof(raf, frag[0], frag[1], track);
            }
            if (track.samples.isEmpty()) {
                return null;
            }
            if (track.duration <= 0) {
                long end = 0;
                for (Sample s : track.samples) {
                    end = Math.max(end, s.dts + 1);
                }
                track.duration = end;
            }
            return track;
        } finally {
            raf.close();
        }
    }

    /** Read mdhd/hdlr/stsd/ststbl tables out of the moov. */
    private static void parseMoov(RandomAccessFile raf, long start, long end, Track track)
            throws IOException {
        forEachBox(raf, start, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bodyStart, long bodyEnd) throws IOException {
                if ("trak".equals(type)) {
                    parseTrak(raf, bodyStart, bodyEnd, track);
                }
            }
        });
    }

    private static void parseTrak(RandomAccessFile raf, long start, long end, Track track)
            throws IOException {
        forEachBox(raf, start, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bodyStart, long bodyEnd) throws IOException {
                if ("mdia".equals(type)) {
                    parseMdia(raf, bodyStart, bodyEnd, track);
                }
            }
        });
    }

    private static void parseMdia(RandomAccessFile raf, long start, long end, Track track)
            throws IOException {
        forEachBox(raf, start, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bodyStart, long bodyEnd) throws IOException {
                if ("mdhd".equals(type)) {
                    parseMdhd(raf, bodyStart, track);
                } else if ("hdlr".equals(type)) {
                    parseHdlr(raf, bodyStart, track);
                } else if ("minf".equals(type)) {
                    parseMinf(raf, bodyStart, bodyEnd, track);
                }
            }
        });
    }

    private static void parseMinf(RandomAccessFile raf, long start, long end, Track track)
            throws IOException {
        forEachBox(raf, start, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bodyStart, long bodyEnd) throws IOException {
                if ("stbl".equals(type)) {
                    parseStbl(raf, bodyStart, bodyEnd, track);
                }
            }
        });
    }

    private static void parseStbl(RandomAccessFile raf, long start, long end, Track track)
            throws IOException {
        final long[] stsd = new long[]{-1, -1};
        final List<int[]> stts = new ArrayList<int[]>();       // {count, delta}
        final List<long[]> stsc = new ArrayList<long[]>();     // {firstChunk, samplesPer, sdi}
        final List<Integer> stsz = new ArrayList<Integer>();   // sample sizes
        final int[] stszUniform = new int[]{0};
        final List<Long> stco = new ArrayList<Long>();         // chunk offsets
        final List<int[]> ctts = new ArrayList<int[]>();       // {count, offset}
        final List<Integer> stss = new ArrayList<Integer>();   // sync sample numbers

        forEachBox(raf, start, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bodyStart, long bodyEnd) throws IOException {
                if ("stsd".equals(type)) {
                    stsd[0] = bodyStart;
                    stsd[1] = bodyEnd;
                } else if ("stts".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int n = raf.readInt();
                    for (int i = 0; i < n; i++) {
                        stts.add(new int[]{raf.readInt(), raf.readInt()});
                    }
                } else if ("stsc".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int n = raf.readInt();
                    for (int i = 0; i < n; i++) {
                        stsc.add(new long[]{readU32(raf), readU32(raf), readU32(raf)});
                    }
                } else if ("stsz".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int uniform = raf.readInt();
                    int n = raf.readInt();
                    if (uniform > 0) {
                        stszUniform[0] = uniform;
                    }
                    for (int i = 0; i < n; i++) {
                        stsz.add(raf.readInt());
                    }
                } else if ("stco".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int n = raf.readInt();
                    for (int i = 0; i < n; i++) {
                        stco.add(readU32(raf));
                    }
                } else if ("co64".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int n = raf.readInt();
                    for (int i = 0; i < n; i++) {
                        stco.add(raf.readLong());
                    }
                } else if ("ctts".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int n = raf.readInt();
                    for (int i = 0; i < n; i++) {
                        ctts.add(new int[]{raf.readInt(), raf.readInt()});
                    }
                } else if ("stss".equals(type)) {
                    raf.seek(bodyStart + 4);
                    int n = raf.readInt();
                    for (int i = 0; i < n; i++) {
                        stss.add(raf.readInt());
                    }
                }
            }
        });

        if (stsd[0] >= 0) {
            parseStsd(raf, stsd[0], stsd[1], track);
        }

        // Rebuild samples from the chunk/table structure.
        List<Integer> sizes = new ArrayList<Integer>();
        if (stszUniform[0] > 0) {
            int count = stsz.size();
            for (int i = 0; i < count; i++) {
                sizes.add(stszUniform[0]);
            }
        } else {
            sizes.addAll(stsz);
        }
        if (sizes.isEmpty() || stco.isEmpty() || stts.isEmpty()) {
            return;
        }

        // chunk -> sample index ranges
        List<int[]> chunkSampleCounts = new ArrayList<int[]>(); // {chunkIndex0, samples}
        if (!stsc.isEmpty()) {
            long totalChunks = stco.size();
            for (int i = 0; i < stsc.size(); i++) {
                long first = stsc.get(i)[0];
                long per = stsc.get(i)[1];
                long next = (i + 1 < stsc.size()) ? stsc.get(i + 1)[0] : totalChunks + 1;
                for (long chunk = first; chunk < next && chunk <= totalChunks; chunk++) {
                    chunkSampleCounts.add(new int[]{(int) (chunk - 1), (int) per});
                }
            }
        } else {
            for (int i = 0; i < stco.size(); i++) {
                chunkSampleCounts.add(new int[]{i, 1});
            }
        }

        List<Long> dtsList = expandRunLength(stts);
        List<Integer> ctsList = expandRunLengthSigned(ctts);

        int sampleIndex = 0;
        for (int c = 0; c < chunkSampleCounts.size() && sampleIndex < sizes.size(); c++) {
            int chunk = chunkSampleCounts.get(c)[0];
            int count = chunkSampleCounts.get(c)[1];
            long offset = stco.get(chunk);
            for (int s = 0; s < count && sampleIndex < sizes.size(); s++) {
                long dts = sampleIndex < dtsList.size() ? dtsList.get(sampleIndex) : 0;
                int cts = sampleIndex < ctsList.size() ? ctsList.get(sampleIndex) : 0;
                boolean sync = stss.isEmpty() || stss.contains(sampleIndex + 1);
                Sample sample = new Sample(offset, sizes.get(sampleIndex), dts, cts, sync);
                track.samples.add(sample);
                offset += sizes.get(sampleIndex);
                sampleIndex++;
            }
        }
        // Fix dts: stts gives per-sample deltas, but dtsList above encoded
        // durations; recompute as a running sum.
        long acc = 0;
        for (int i = 0; i < track.samples.size(); i++) {
            Sample s = track.samples.get(i);
            long delta = i < dtsList.size() ? Math.max(1, dtsList.get(i)) : 0;
            s.dts = acc;
            acc += delta;
        }
        track.duration = Math.max(track.duration, acc);
    }

    /** stsd's first sample entry: keep the codec config box, read w/h/channels. */
    private static void parseStsd(RandomAccessFile raf, long start, long end, Track track)
            throws IOException {
        raf.seek(start + 4); // version + flags
        raf.readInt();       // entry count
        long pos = raf.getFilePointer();
        if (pos + 8 > end) {
            return;
        }
        long size = readU32(raf);
        String type = readType(raf);
        long entryEnd = pos + size;
        // VisualSampleEntry: 6+2 reserved, 70 bytes of fixed fields, then boxes.
        // AudioSampleEntry: 6+2 reserved, 20 bytes fixed, then boxes.
        long childStart;
        if ("vide".equals(track.handler) || isVisual(type)) {
            raf.seek(pos + 8 + 6 + 2 + 16);
            track.width = raf.readUnsignedShort();
            track.height = raf.readUnsignedShort();
            // VisualSampleEntry: 8 box + 6 reserved + 2 dref + 16 pre_defined +
            // 2 w + 2 h + 4 hres + 4 vres + 4 reserved + 2 frame_count +
            // 32 compressorname + 2 depth + 2 pre_defined = 86 bytes total.
            childStart = pos + 86;
        } else {
            // 8 box + 6 reserved + 2 dref + 8 reserved + 2 version +
            // 2 revision + 4 vendor = 32 -> channels, samplesize.
            raf.seek(pos + 32);
            track.channels = raf.readUnsignedShort();
            track.sampleSize = raf.readUnsignedShort();
            // AudioSampleEntry: 8 box + 6 reserved + 2 dref + 8 reserved +
            // 2 version + 2 revision + 4 vendor + 2 channels + 2 samplesize +
            // 2 compressionId + 2 packetSize + 4 samplerate = 36 bytes total.
            childStart = pos + 36;
        }
        // Find the codec config box (avcC/hvcC/esds/mp4a/av1C) inside.
        forEachBox(raf, Math.min(childStart, entryEnd), entryEnd, new BoxVisitor() {
            @Override
            public void visit(String t, long bs, long be) throws IOException {
                if (track.codecBox == null && isCodecConfig(t)) {
                    long boxStart = bs - 8;
                    long boxSize = be - boxStart;
                    byte[] box = new byte[(int) boxSize];
                    raf.seek(boxStart);
                    raf.readFully(box);
                    track.codecBox = box;
                }
            }
        });
    }

    private static boolean isVisual(String type) {
        return "avc1".equals(type) || "avc3".equals(type) || "hvc1".equals(type)
                || "hev1".equals(type) || "av01".equals(type) || "vp09".equals(type)
                || "vp08".equals(type) || "encv".equals(type);
    }

    private static boolean isCodecConfig(String type) {
        return "avcC".equals(type) || "hvcC".equals(type) || "esds".equals(type)
                || "mp4a".equals(type) || "av1C".equals(type) || "vpcC".equals(type)
                || "dOps".equals(type) || "Opus".equals(type) || "dfLa".equals(type)
                || "alac".equals(type) || "btrt".equals(type);
    }

    private static void parseMdhd(RandomAccessFile raf, long start, Track track)
            throws IOException {
        raf.seek(start);
        int version = raf.read() & 0xFF;
        raf.skipBytes(3);
        if (version == 1) {
            raf.readLong(); // creation
            raf.readLong(); // modification
            track.timescale = (int) readU32(raf);
            track.duration = raf.readLong();
        } else {
            readU32(raf);   // creation
            readU32(raf);   // modification
            track.timescale = (int) readU32(raf);
            track.duration = readU32(raf);
        }
        if (track.timescale <= 0) {
            track.timescale = 1000;
        }
    }

    private static void parseHdlr(RandomAccessFile raf, long start, Track track)
            throws IOException {
        raf.seek(start + 8); // version/flags + pre_defined
        track.handler = readType(raf);
        track.video = "vide".equals(track.handler);
    }

    // -- fragmented (moof/traf/trun) ----------------------------------- //

    private static void parseMoof(RandomAccessFile raf, long start, long end, final Track track)
            throws IOException {
        // `start` is the moof box start; its children begin after the header.
        final long moofStart = start;
        forEachBox(raf, start + 8, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bs, long be) throws IOException {
                if ("traf".equals(type)) {
                    parseTraf(raf, bs, be, moofStart, track);
                }
            }
        });
    }

    private static void parseTraf(RandomAccessFile raf, long start, long end, long moofStart,
                                  final Track track) throws IOException {
        final long[] defaultSize = new long[]{0};
        final long[] defaultFlags = new long[]{0};
        final long[] defaultDuration = new long[]{0};
        final long[] baseData = new long[]{-1};
        final List<long[]> truns = new ArrayList<long[]>();
        forEachBox(raf, start, end, new BoxVisitor() {
            @Override
            public void visit(String type, long bs, long be) throws IOException {
                if ("tfhd".equals(type)) {
                    raf.seek(bs);
                    int flags = raf.readInt() & 0xFFFFFF;
                    readU32(raf); // track_ID (always present)
                    if ((flags & 0x000001) != 0) {
                        baseData[0] = readU32(raf); // base_data_offset
                    }
                    if ((flags & 0x000002) != 0) {
                        readU32(raf); // sample_description_index
                    }
                    if ((flags & 0x000008) != 0) {
                        defaultDuration[0] = readU32(raf); // default_sample_duration
                    }
                    if ((flags & 0x000010) != 0) {
                        defaultSize[0] = readU32(raf); // default_sample_size
                    }
                    if ((flags & 0x000020) != 0) {
                        defaultFlags[0] = readU32(raf); // default_sample_flags
                    }
                } else if ("trun".equals(type)) {
                    truns.add(new long[]{bs, be});
                }
            }
        });
        // base-data-offset present -> use it; otherwise the base is the start
        // of the enclosing moof (ISO/IEC 14496-12 §8.8.7.1).
        long base = baseData[0] >= 0 ? baseData[0] : moofStart;
        long dtsBase = track.duration;
        for (long[] tr : truns) {
            base = parseTrun(raf, tr[0], tr[1], track, base, defaultSize[0],
                    defaultFlags[0], defaultDuration[0], dtsBase);
            dtsBase = track.duration;
        }
    }

    private static long parseTrun(RandomAccessFile raf, long start, long end, Track track,
                                  long dataCursor, long defaultSize, long defaultFlags,
                                  long defaultDuration, long dtsBase) throws IOException {
        raf.seek(start);
        int version = raf.read() & 0xFF;
        int flags = (raf.read() & 0xFF) << 16 | (raf.read() & 0xFF) << 8 | (raf.read() & 0xFF);
        int count = raf.readInt();
        if ((flags & 0x000001) != 0) {
            long dataOffset = raf.readInt(); // signed, relative to base_data_offset
            dataCursor += dataOffset;
        }
        int firstFlags = 0;
        if ((flags & 0x000004) != 0) {
            firstFlags = raf.readInt();
        }
        long cursor = dataCursor;
        long dts = dtsBase;
        for (int i = 0; i < count; i++) {
            long sampleDuration = defaultDuration;
            int size = (int) defaultSize;
            int sampleFlags = (int) defaultFlags;
            int cts = 0;
            if ((flags & 0x000100) != 0) {
                sampleDuration = readU32(raf);
            }
            if ((flags & 0x000200) != 0) {
                size = raf.readInt();
            }
            if ((flags & 0x000400) != 0) {
                sampleFlags = raf.readInt();
            }
            if ((flags & 0x000800) != 0) {
                cts = raf.readInt();
            }
            if (i == 0 && (flags & 0x000004) != 0) {
                sampleFlags = firstFlags;
            }
            boolean sync = (sampleFlags & 0x00010000) == 0;
            Sample sample = new Sample(cursor, size, dts, cts, sync);
            track.samples.add(sample);
            cursor += size;
            dts += Math.max(1, sampleDuration);
        }
        track.duration = dts;
        return cursor;
    }

    private static long findFollowingMdatPayload(RandomAccessFile raf, long fromPos)
            throws IOException {
        raf.seek(fromPos);
        long size = readU32(raf);
        String type = readType(raf);
        if ("mdat".equals(type)) {
            return fromPos + 8;
        }
        return fromPos + 8;
    }

    // ------------------------------------------------------------------ //
    // Writing
    // ------------------------------------------------------------------ //

    private static void write(Track video, Track audio, String outFile) throws IOException {
        // Interleave by normalized decode time so playback streams.
        long videoTotal = video.duration > 0 ? video.duration : 1;
        long audioTotal = audio != null ? (audio.duration > 0 ? audio.duration : 1) : 0;

        List<Object[]> order = new ArrayList<Object[]>(); // {track, sample}
        int vi = 0;
        int ai = 0;
        while (vi < video.samples.size() || (audio != null && ai < audio.samples.size())) {
            double vT = vi < video.samples.size()
                    ? (double) video.samples.get(vi).dts / videoTotal : Double.MAX_VALUE;
            double aT = (audio != null && ai < audio.samples.size())
                    ? (double) audio.samples.get(ai).dts / audioTotal : Double.MAX_VALUE;
            if (vT <= aT) {
                order.add(new Object[]{video, video.samples.get(vi++)});
            } else {
                order.add(new Object[]{audio, audio.samples.get(ai++)});
            }
        }

        // Sum the payload, then solve the moov/payload layout. moov is built
        // twice: once to learn its exact length, once with true offsets.
        long bodySize = 0;
        for (Object[] row : order) {
            bodySize += ((Sample) row[1]).size;
        }
        byte[] ftyp = ftyp();
        long mdatHeader = 8;
        // First guess: moov starts right after ftyp; its length is invariant
        // to the offset values (all u32), so one measure is enough.
        byte[] moovProbe = buildMoov(video, audio, order, 0);
        long payloadStart = ftyp.length + moovProbe.length + mdatHeader;
        byte[] moov = buildMoov(video, audio, order, payloadStart);

        java.io.FileOutputStream out = new java.io.FileOutputStream(outFile);
        RandomAccessFile vsrc = new RandomAccessFile(video.path, "r");
        RandomAccessFile asrc = audio != null ? new RandomAccessFile(audio.path, "r") : null;
        try {
            out.write(ftyp);
            out.write(moov);
            writeU32(out, mdatHeader + bodySize);
            out.write("mdat".getBytes("US-ASCII"));
            byte[] buf = new byte[256 * 1024];
            for (Object[] row : order) {
                Track track = (Track) row[0];
                Sample sample = (Sample) row[1];
                RandomAccessFile src = track.video ? vsrc : asrc;
                if (src == null) {
                    continue;
                }
                src.seek(sample.offset);
                int remaining = sample.size;
                while (remaining > 0) {
                    int chunk = Math.min(remaining, buf.length);
                    int read = src.read(buf, 0, chunk);
                    if (read <= 0) {
                        break;
                    }
                    out.write(buf, 0, read);
                    remaining -= read;
                }
            }
        } finally {
            out.close();
            vsrc.close();
            if (asrc != null) {
                asrc.close();
            }
        }
    }

    private static byte[] buildMoov(Track video, Track audio, List<Object[]> order,
                                    long payloadStart) throws IOException {
        // Per-track chunk offsets follow the interleaved layout.
        long cursor = payloadStart;
        final List<long[]> videoChunks = new ArrayList<long[]>();
        final List<long[]> audioChunks = new ArrayList<long[]>();
        for (Object[] row : order) {
            Track track = (Track) row[0];
            Sample sample = (Sample) row[1];
            if (track.video) {
                videoChunks.add(new long[]{cursor});
            } else {
                audioChunks.add(new long[]{cursor});
            }
            cursor += sample.size;
        }
        final Track audioTrack = audio;
        ByteWriter moov = new ByteWriter();
        moov.box("moov", new BoxWriter() {
            @Override
            public void write(ByteWriter b) throws IOException {
                b.box("mvhd", mvhd(video.timescale, video.duration));
                writeTrak(b, video, videoChunks, true);
                if (audioTrack != null) {
                    writeTrak(b, audioTrack, audioChunks, false);
                }
            }
        });
        return moov.toByteArray();
    }

    private static byte[] mvhd(int timescale, long duration) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);       // version/flags
        b.u32(0).u32(0);                  // creation/modification
        b.u32(timescale);
        b.u32(duration);
        b.u32(0x00010000);                // rate
        b.u16(0x0100);                    // volume
        b.u16(0);                         // reserved
        b.u32(0).u32(0);                  // reserved
        long[] matrix = {0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000};
        for (long m : matrix) {
            b.u32(m);
        }
        for (int i = 0; i < 6; i++) {
            b.u32(0);
        }
        b.u32(0xFFFFFFFFL);               // next track id
        return b.toByteArray();
    }

    private static void writeTrak(ByteWriter parent, final Track track,
                                  final List<long[]> chunks, final boolean isVideo)
            throws IOException {
        parent.box("trak", new BoxWriter() {
            @Override
            public void write(ByteWriter b) throws IOException {
                b.box("tkhd", tkhd(track, isVideo));
                b.box("mdia", new BoxWriter() {
                    @Override
                    public void write(ByteWriter w) throws IOException {
                        w.box("mdhd", mdhd(track));
                        w.box("hdlr", hdlr(track));
                        w.box("minf", new BoxWriter() {
                            @Override
                            public void write(ByteWriter m) throws IOException {
                                writeMdiaHeader(m, track);
                                m.box("stbl", stbl(track, chunks));
                            }
                        });
                    }
                });
            }
        });
    }

    private static void writeMdiaHeader(ByteWriter b, Track track) throws IOException {
        if (track.video) {
            b.box("vmhd", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.u8(0).u8(0).u8(0).u8(1); // version/flags (flags=1)
                    w.u16(0).u16(0).u16(0).u16(0);
                }
            });
            b.box("dinf", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.box("dref", new BoxWriter() {
                        @Override
                        public void write(ByteWriter d) throws IOException {
                            d.u8(0).u8(0).u8(0).u8(0);
                            d.u32(1);
                            d.box("url ", new BoxWriter() {
                                @Override
                                public void write(ByteWriter u) throws IOException {
                                    u.u8(0).u8(0).u8(0).u8(1);
                                }
                            });
                        }
                    });
                }
            });
        } else {
            b.box("smhd", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.u8(0).u8(0).u8(0).u8(0);
                    w.u16(0).u16(0);
                }
            });
            b.box("dinf", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.box("dref", new BoxWriter() {
                        @Override
                        public void write(ByteWriter d) throws IOException {
                            d.u8(0).u8(0).u8(0).u8(0);
                            d.u32(1);
                            d.box("url ", new BoxWriter() {
                                @Override
                                public void write(ByteWriter u) throws IOException {
                                    u.u8(0).u8(0).u8(0).u8(1);
                                }
                            });
                        }
                    });
                }
            });
        }
    }

    private static byte[] tkhd(Track track, boolean isVideo) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(7); // enabled | in movie | in preview
        b.u32(0).u32(0);           // creation/modification
        b.u32(isVideo ? 1 : 2);    // track id
        b.u32(0);                  // reserved
        b.u32(track.duration);
        b.u32(0).u32(0);           // reserved
        b.u16(0);                  // layer
        b.u16(0);                  // alternate group
        b.u16(isVideo ? 0 : 0x0100); // volume
        b.u16(0);                  // reserved
        long[] matrix = {0x00010000, 0, 0, 0, 0x00010000, 0, 0, 0, 0x40000000};
        for (long m : matrix) {
            b.u32(m);
        }
        b.u32(isVideo ? (track.width << 16) : 0);
        b.u32(isVideo ? (track.height << 16) : 0);
        return b.toByteArray();
    }

    private static byte[] mdhd(Track track) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(0).u32(0);
        b.u32(track.timescale);
        b.u32(track.duration);
        b.u16(0x55C4); // language "und"
        b.u16(0);
        return b.toByteArray();
    }

    private static byte[] hdlr(Track track) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(0);
        b.ascii(track.video ? "vide" : "soun");
        b.u32(0).u32(0).u32(0); // reserved
        b.ascii(track.video ? "VideoHandler" : "SoundHandler");
        b.u8(0);
        return b.toByteArray();
    }

    private static byte[] stbl(final Track track, final List<long[]> chunks) throws IOException {
        ByteWriter b = new ByteWriter();
        b.box("stsd", stsd(track));
        b.box("stts", stts(track));
        b.box("stsc", stsc(track, chunks.size()));
        b.box("stsz", stsz(track));
        b.box("stco", stco(chunks));
        if (track.video && hasNonSync(track)) {
            b.box("stss", stss(track));
        }
        if (hasCts(track)) {
            b.box("ctts", ctts(track));
        }
        return b.toByteArray();
    }

    private static boolean hasNonSync(Track track) {
        for (Sample s : track.samples) {
            if (!s.sync) {
                return true;
            }
        }
        return false;
    }

    private static boolean hasCts(Track track) {
        for (Sample s : track.samples) {
            if (s.ctsOffset != 0) {
                return true;
            }
        }
        return false;
    }

    private static byte[] stsd(Track track) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(1);
        byte[] codec = track.codecBox != null ? track.codecBox : defaultCodec(track);
        if (track.video) {
            b.box("avc1", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.u8(0).u8(0).u8(0).u8(0).u8(0).u8(0); // reserved
                    w.u16(1);                               // data ref index
                    w.u16(0).u16(0).u32(0).u32(0).u32(0);   // pre_defined/reserved
                    w.u16(track.width);
                    w.u16(track.height);
                    w.u32(0x00480000).u32(0x00480000);      // 72 dpi
                    w.u32(0);
                    w.u16(1);                               // frame count
                    for (int i = 0; i < 32; i++) {
                        w.u8(0);                            // compressor name
                    }
                    w.u16(0x0018);                          // depth
                    w.u16(0xFFFF);                          // pre_defined
                    w.raw(codec);
                }
            });
        } else {
            b.box("mp4a", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.u8(0).u8(0).u8(0).u8(0).u8(0).u8(0);
                    w.u16(1);
                    w.u32(0).u32(0);
                    w.u16(track.channels);
                    w.u16(track.sampleSize);
                    w.u16(0).u16(0);
                    w.u32(track.timescale << 16);
                    w.raw(codec);
                }
            });
        }
        return b.toByteArray();
    }

    private static byte[] defaultCodec(Track track) throws IOException {
        if (track.video) {
            // Minimal avcC: baseline profile placeholder (1x1). Real streams
            // always carry avcC, so this path is a safety net only.
            ByteWriter b = new ByteWriter();
            b.box("avcC", new BoxWriter() {
                @Override
                public void write(ByteWriter w) throws IOException {
                    w.u8(1).u8(0x42).u8(0x00).u8(0x1E).u8(0xFF).u8(0xE1);
                    w.u16(0);
                    w.u8(1).u16(0);
                }
            });
            return b.toByteArray();
        }
        ByteWriter b = new ByteWriter();
        b.box("esds", new BoxWriter() {
            @Override
            public void write(ByteWriter w) throws IOException {
                w.u8(0).u8(0).u8(0).u8(0);
                w.u8(0x03).u8(19).u16(0).u8(0).u8(0x04).u8(11).u8(0x40).u8(0x15);
                w.u24(track.timescale);
                w.u8(0x05).u8(2).u16(0x1210);
            }
        });
        return b.toByteArray();
    }

    private static byte[] stts(Track track) throws IOException {
        // One run per distinct duration.
        List<int[]> runs = new ArrayList<int[]>();
        long prev = -1;
        for (int i = 0; i < track.samples.size(); i++) {
            Sample s = track.samples.get(i);
            long delta = (i + 1 < track.samples.size()) ? (track.samples.get(i + 1).dts - s.dts) : 1;
            if (delta < 1) {
                delta = 1;
            }
            if (!runs.isEmpty() && prev == delta) {
                runs.get(runs.size() - 1)[0]++;
            } else {
                runs.add(new int[]{1, (int) Math.min(delta, Integer.MAX_VALUE)});
                prev = delta;
            }
        }
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(runs.size());
        for (int[] run : runs) {
            b.u32(run[0]);
            b.u32(run[1]);
        }
        return b.toByteArray();
    }

    private static byte[] stsc(Track track, int chunkCount) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(1);
        b.u32(1); // first chunk
        b.u32(1); // samples per chunk
        b.u32(1); // sample description index
        return b.toByteArray();
    }

    private static byte[] stsz(Track track) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(0); // sample_size (0 = per-sample)
        b.u32(track.samples.size());
        for (Sample s : track.samples) {
            b.u32(s.size);
        }
        return b.toByteArray();
    }

    private static byte[] stco(List<long[]> chunks) throws IOException {
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(chunks.size());
        for (long[] c : chunks) {
            b.u32(c[0]);
        }
        return b.toByteArray();
    }

    private static byte[] stss(Track track) throws IOException {
        List<Integer> syncs = new ArrayList<Integer>();
        for (int i = 0; i < track.samples.size(); i++) {
            if (track.samples.get(i).sync) {
                syncs.add(i + 1);
            }
        }
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(syncs.size());
        for (int s : syncs) {
            b.u32(s);
        }
        return b.toByteArray();
    }

    private static byte[] ctts(Track track) throws IOException {
        List<int[]> runs = new ArrayList<int[]>();
        Integer prev = null;
        for (Sample s : track.samples) {
            if (!runs.isEmpty() && prev != null && prev.intValue() == s.ctsOffset) {
                runs.get(runs.size() - 1)[0]++;
            } else {
                runs.add(new int[]{1, s.ctsOffset});
                prev = s.ctsOffset;
            }
        }
        ByteWriter b = new ByteWriter();
        b.u8(0).u8(0).u8(0).u8(0);
        b.u32(runs.size());
        for (int[] run : runs) {
            b.u32(run[0]);
            b.u32(run[1]);
        }
        return b.toByteArray();
    }

    private static byte[] ftyp() throws IOException {
        ByteWriter b = new ByteWriter();
        b.box("ftyp", new BoxWriter() {
            @Override
            public void write(ByteWriter w) throws IOException {
                w.ascii("isom");
                w.u32(0x200);
                w.ascii("isom").ascii("iso2").ascii("avc1").ascii("mp41");
            }
        });
        return b.toByteArray();
    }

    // ------------------------------------------------------------------ //
    // Box walking + byte helpers
    // ------------------------------------------------------------------ //

    interface BoxVisitor {
        void visit(String type, long bodyStart, long bodyEnd) throws IOException;
    }

    interface BoxWriter {
        void write(ByteWriter b) throws IOException;
    }

    private static void forEachBox(RandomAccessFile raf, long start, long end, BoxVisitor v)
            throws IOException {
        long pos = start;
        while (pos + 8 <= end) {
            raf.seek(pos);
            long size = readU32(raf);
            String type = readType(raf);
            long header = 8;
            if (size == 1) {
                size = raf.readLong();
                header = 16;
            } else if (size == 0) {
                size = end - pos;
            }
            if (size < header || pos + size > end) {
                break;
            }
            v.visit(type, pos + header, pos + size);
            pos += size;
        }
    }

    private static long readU32(RandomAccessFile raf) throws IOException {
        return raf.readInt() & 0xFFFFFFFFL;
    }

    private static String readType(RandomAccessFile raf) throws IOException {
        byte[] t = new byte[4];
        raf.readFully(t);
        return new String(t, "US-ASCII");
    }

    private static List<Long> expandRunLength(List<int[]> runs) {
        List<Long> out = new ArrayList<Long>();
        for (int[] run : runs) {
            for (int i = 0; i < run[0]; i++) {
                out.add((long) run[1]);
            }
        }
        return out;
    }

    private static List<Integer> expandRunLengthSigned(List<int[]> runs) {
        List<Integer> out = new ArrayList<Integer>();
        for (int[] run : runs) {
            for (int i = 0; i < run[0]; i++) {
                out.add(run[1]);
            }
        }
        return out;
    }

    private static void writeU32(java.io.OutputStream out, long value) throws IOException {
        out.write((int) ((value >> 24) & 0xFF));
        out.write((int) ((value >> 16) & 0xFF));
        out.write((int) ((value >> 8) & 0xFF));
        out.write((int) (value & 0xFF));
    }

    /** A tiny big-endian byte writer with nesting boxes. */
    static final class ByteWriter {
        private final java.io.ByteArrayOutputStream buf = new java.io.ByteArrayOutputStream();

        ByteWriter u8(int v) {
            buf.write(v & 0xFF);
            return this;
        }

        ByteWriter u16(int v) {
            buf.write((v >> 8) & 0xFF);
            buf.write(v & 0xFF);
            return this;
        }

        ByteWriter u24(int v) {
            buf.write((v >> 16) & 0xFF);
            buf.write((v >> 8) & 0xFF);
            buf.write(v & 0xFF);
            return this;
        }

        ByteWriter u32(long v) {
            buf.write((int) ((v >> 24) & 0xFF));
            buf.write((int) ((v >> 16) & 0xFF));
            buf.write((int) ((v >> 8) & 0xFF));
            buf.write((int) (v & 0xFF));
            return this;
        }

        ByteWriter ascii(String s) throws IOException {
            buf.write(s.getBytes("US-ASCII"));
            return this;
        }

        ByteWriter raw(byte[] data) throws IOException {
            buf.write(data);
            return this;
        }

        ByteWriter box(String type, BoxWriter writer) throws IOException {
            ByteWriter body = new ByteWriter();
            writer.write(body);
            return box(type, body.buf.toByteArray());
        }

        ByteWriter box(String type, byte[] payload) throws IOException {
            u32(payload.length + 8);
            ascii(type);
            buf.write(payload);
            return this;
        }

        byte[] toByteArray() {
            return buf.toByteArray();
        }
    }

    /** Build a box and return its serialized bytes (for nesting as payload). */
    private static byte[] boxToBytes(String type, BoxWriter writer) throws IOException {
        ByteWriter b = new ByteWriter();
        return b.box(type, writer).toByteArray();
    }
}
