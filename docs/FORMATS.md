# Textures (TEXT and TEXD)

textures are supported by SMF, so that workflow is used.
original textures are extracted using Tonytools, converted to TGA, and then edited.
conversion back to TEXT and TEXD is handled by SMF during mod deploy.

> [!TIP]
> Photoshop no longer has a filter for normal maps, so instead i used photopea.

# Models (PRIM)

models (and their materials and collision meshes) inserted by the mod are created using Blender, and exported using [io_scene_glacier](https://github.com/glacier-modding/io_scene_glacier) exporter.
i'm basically following the guide at https://glaciermodding.org/docs/modding/hitman/customcampaigns/geometry_new for this, with some minor tweaks here and there.

to get all three main texture types (diffuse, normal, and specular) working with the exporter, principled BSDF shader is used.
diffuse texture is plugged directly into the base color input, normal map texture is plugged first into a "Normal Map" node, then into the normal input, and specular texture is plugged into the Specular > IOR Level input:

| ![shader setup](./blender_shader_setup.png) |
| ------------------------------------------- |
| shader setup in Blender                     |

# UI Graphics (GFXI)

GFXI files don't seem to any direct support via SMF, but they're pretty straight-forward as they are just Microsoft DirectDraw Surface (DDS) with BC7 compression.

export as .GFXI using GlacierKit for reference, then open the .GFXI in Photoshop using the [Intel Texture Works Plugin](https://gametechdev.github.io/Intel-Texture-Works-Plugin/) (or NVIDIA Texture Tools, but that seems somewhat outdated imo).
edit texture normally, then save back as .DDS with BC7 compression, and (if needed) change file extension back to .GFXI.
place the .GFXI and .GFXI.meta files in the correct chunk's folder, and SMF will take care of the rest during deploy.

| ![gfxi export settings](./gfxi_export_settings.png) |
| --------------------------------------------------- |
| GFXI export settings in Photoshop                   |
