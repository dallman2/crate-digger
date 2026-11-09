"""Export tracks to Rekordbox XML format.

Rekordbox ignores BPM/Key tags in audio files and always re-analyzes.
The only way to import BPM/Key data is via XML import.
"""

import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .cache import Cache
from .models import ProcessingState


def generate_rekordbox_xml(
    cache: Cache,
    output_path: Path,
    collection_name: str = "Crate Digger Import",
) -> int:
    """Generate Rekordbox XML file from cache.
    
    Args:
        cache: Cache with processed tracks
        output_path: Path to write XML file
        collection_name: Name for the playlist
        
    Returns:
        Number of tracks exported
    """
    # Create root element
    root = ET.Element("DJ_PLAYLISTS")
    root.set("Version", "1.0.0")
    
    # Product info
    product = ET.SubElement(root, "PRODUCT")
    product.set("Name", "Crate Digger")
    product.set("Version", "0.1.0")
    product.set("Company", "")
    
    # Collection
    collection = ET.SubElement(root, "COLLECTION")
    collection.set("Entries", "0")  # Will update later
    
    # Playlists
    playlists = ET.SubElement(root, "PLAYLISTS")
    root_node = ET.SubElement(playlists, "NODE")
    root_node.set("Type", "0")
    root_node.set("Name", "ROOT")
    root_node.set("Count", "1")
    
    playlist_node = ET.SubElement(root_node, "NODE")
    playlist_node.set("Type", "1")
    playlist_node.set("Name", collection_name)
    playlist_node.set("KeyType", "0")
    
    track_count = 0
    
    # This is a sync function, so we need to use the sync interface
    import sqlite3
    conn = sqlite3.connect(cache.db_path)
    conn.row_factory = sqlite3.Row
    
    cursor = conn.execute(
        "SELECT * FROM tracks WHERE state IN (?, ?, ?)",
        (ProcessingState.ANALYZED.value, ProcessingState.TAGGED.value, ProcessingState.ENRICHED.value)
    )
    
    for row in cursor:
        file_path = Path(row["file_path"])
        
        if not file_path.exists():
            continue
            
        track_count += 1
        track_id = track_count
        
        # Parse stored data
        mb_response = None
        analysis = None
        
        if row["musicbrainz_response"]:
            import json
            mb_response = json.loads(row["musicbrainz_response"])
            
        if row["analysis_result"]:
            import json
            analysis = json.loads(row["analysis_result"])
        
        # Create TRACK element
        track = ET.SubElement(collection, "TRACK")
        track.set("TrackID", str(track_id))
        
        # File location (Rekordbox needs file:// URI)
        location = "file://localhost" + quote(str(file_path.absolute()))
        track.set("Location", location)
        
        # Basic info
        if mb_response:
            if mb_response.get("title"):
                track.set("Name", mb_response["title"])
            if mb_response.get("artist"):
                track.set("Artist", mb_response["artist"])
            if mb_response.get("album"):
                track.set("Album", mb_response["album"])
            if mb_response.get("genre"):
                track.set("Genre", mb_response["genre"])
            if mb_response.get("year"):
                track.set("Year", str(mb_response["year"]))
        
        # BPM and Key - THE IMPORTANT PART
        if analysis:
            if analysis.get("bpm"):
                # Rekordbox expects BPM as string with 2 decimal places
                bpm = float(analysis["bpm"])
                track.set("AverageBpm", f"{bpm:.2f}")
            if analysis.get("key"):
                track.set("Tonality", analysis["key"])
        
        # File info
        track.set("Kind", "MP3 File")  # TODO: detect actual format
        
        # Get file size
        try:
            size = file_path.stat().st_size
            track.set("Size", str(size))
        except:
            pass
        
        # Add to playlist
        playlist_track = ET.SubElement(playlist_node, "TRACK")
        playlist_track.set("Key", str(track_id))
    
    conn.close()
    
    # Update counts
    collection.set("Entries", str(track_count))
    playlist_node.set("Entries", str(track_count))
    
    # Write XML
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    
    with open(output_path, "wb") as f:
        tree.write(f, encoding="UTF-8", xml_declaration=True)
    
    return track_count


async def export_to_rekordbox_xml(
    cache_path: Path,
    output_path: Path,
    collection_name: str = "Crate Digger Import",
) -> int:
    """Async wrapper for XML export.
    
    Args:
        cache_path: Path to cache database
        output_path: Path to write XML file
        collection_name: Name for the playlist
        
    Returns:
        Number of tracks exported
    """
    cache = Cache(cache_path)
    await cache.connect()
    
    try:
        # Run sync function
        import asyncio
        loop = asyncio.get_event_loop()
        count = await loop.run_in_executor(
            None,
            lambda: generate_rekordbox_xml(cache, output_path, collection_name)
        )
        return count
    finally:
        await cache.close()
