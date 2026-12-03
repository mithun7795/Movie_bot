
import difflib
import unicodedata

def normalize_movie_text(text):
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = text.replace("_", " ").replace("-", " ")
    return " ".join(re.findall(r"[\w]+", text, flags=re.UNICODE))


def search_movies(query):
    query = query.strip()
    normalized_query = normalize_movie_text(query)

    if len(normalized_query.replace(" ", "")) < 3:
        return []

    matched_movies = []
    offset = 0
    page_size = 1000

    try:
        while True:
            response = HTTP.get(
                SUPABASE_TABLE,
                headers=SUPABASE_HEADERS,
                params={
                    "select": "movie_key,title,file_id,file_type",
                    "order": "created_at.desc",
                    "limit": page_size,
                    "offset": offset,
                },
                timeout=(10, 30),
            )
            response.raise_for_status()
            results = response.json()

            if not results:
                break

            for movie in results:
                stored_name = clean_movie_name(movie.get("title", ""))
                normalized_title = normalize_movie_text(stored_name)

                if not normalized_title:
                    continue

                # Exact full-title match
                if normalized_title == normalized_query:
                    matched_movies.append(movie)
                    continue

                # Match only small spelling differences in full titles
                similarity = difflib.SequenceMatcher(
                    None, normalized_query, normalized_title
                ).ratio()

                if similarity >= 0.88:
                    matched_movies.append(movie)

            if len(results) < page_size:
                break

            offset += page_size

        logging.info(
            "FULL NAME SEARCH: query=%s matches=%s",
            normalized_query,
            len(matched_movies),
        )

        return matched_movies

    except Exception:
        logging.exception("Movie search failed")
        return None
