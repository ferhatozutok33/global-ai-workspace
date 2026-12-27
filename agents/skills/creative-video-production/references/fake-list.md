# What Gives a Computer Picture Away

> Adapted from [seeconever/motion-studio](https://github.com/seeconever/motion-studio) (`MIT License`, Copyright (c) 2026 seeconever). See `~/.agents/tools/creative-studio/THIRD_PARTY_MOTION_STUDIO_LICENSE.txt`.

Use it when you name the three most fake things during look-dev review. Order matters: **light, contact, scale, material, camera, then effects.**

| What you see | What is usually wrong | Try |
|---|---|---|
| Object floats | no contact shadow, or a shadow lighter than the gap would be | ambient occlusion or path traced light, sink it 1 to 3 mm, dirt at the contact line |
| Everything equally bright | fill light from all sides | cut ambient light by half, let the far side go dark |
| Plastic look | one roughness value over the whole surface | roughness map with smudges and wear, edges slightly brighter |
| Toy scale | textures too big, blur too strong, motion too fast | real sizes in metres, smaller grain, slower heavy things |
| Leopard spots on rock, wood, skin | bump far too strong, or detail tied to the object so big things get big spots | sample noise in world size, bump depth under 5% of the feature, fade fine detail with distance |
| Straight facets on a round outline | too few triangles close to the camera | more detail only for objects that fill a tenth of the frame or more |
| Razor edges | no bevel | 0.5 to 2 mm bevel on hard objects |
| Clean and new | no history | dust on top faces, scratches where hands touch, water marks where water runs |
| Copy and paste | same mesh, same turn, same spacing | seeds for size, turn, colour, tilt. Remove a few. Break the line once |
| Grey haze | fog without a light behind it | fog only shows where light passes, so place the light first |
| Glowing soup | bloom on everything | bloom only above white, small radius plus one wide weak layer |
| Dead black or milky black | tone mapping twice, or wrong colour space | one tone mapping step at the end, textures in sRGB, data maps linear |
| Flat glass | no thickness, nothing to reflect | give it thickness, add bright shapes for it to reflect |
| Fake water | one wave size, foam painted on top | 3 or more wave sizes, foam born where waves break, darker where deep |
| Video game camera | constant speed, starts and stops at once | ease in and out over 0.5 s, small late reaction, one reason to move |
| Smoke of discs | big round sprites | many small ones, stretched along speed, lit from behind |
| Cheap graphic | every element fades in | things arrive, get pushed, unfold, or were there from frame 0 |
| Cheap type | default font, all one size | one characterful face, strong size contrast, tight big letters |

## Useful Habits

- Squint, or shrink the frame to 120 px wide. If the hero disappears, it is a light problem.
- Turn the frame to grey. If it goes flat, colour was hiding weak values.
- Flip it left to right. Bad balance shows at once.
- Crop 100% near the hero and at one corner. Corners are where laziness lives.
