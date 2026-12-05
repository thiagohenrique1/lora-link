/* Places the packed video in flash next to the code. */
    .section .rodata.video, "a"
    .balign 4
    .global video_start
video_start:
    .incbin "data/video.bin"
    .global video_end
video_end:
