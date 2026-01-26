// Recommendations page JavaScript

let currentFilters = {};

async function loadRecommendations() {
    console.log('[Recommendations] loadRecommendations() called');
    
    const loadingEl = document.getElementById('loading');
    const errorEl = document.getElementById('error');
    const listEl = document.getElementById('recommendations-list');
    const emptyEl = document.getElementById('empty-state');
    
    if (!loadingEl || !errorEl || !listEl || !emptyEl) {
        console.error('[Recommendations] Required DOM elements not found');
        return;
    }
    
    loadingEl.style.display = 'block';
    errorEl.style.display = 'none';
    listEl.innerHTML = '';
    emptyEl.style.display = 'none';
    
    // Build query params
    const params = new URLSearchParams({
        user_id: 1,
        limit: 50,
    });
    
    const fandom = document.getElementById('fandom-filter').value;
    const rating = document.getElementById('rating-filter').value;
    const completeOnly = document.getElementById('complete-only').checked;
    const minWords = document.getElementById('min-words').value;
    const maxWords = document.getElementById('max-words').value;
    
    if (fandom) params.append('fandom', fandom);
    if (rating) params.append('rating', rating);
    if (completeOnly) params.append('is_complete', 'true');
    if (minWords) params.append('min_word_count', minWords);
    if (maxWords) params.append('max_word_count', maxWords);
    
    try {
        const url = `/api/v1/recommendations?${params}`;
        console.log('[Recommendations] Fetching:', url);
        const response = await fetch(url);
        
        if (!response.ok) {
            let errorMessage = `HTTP ${response.status}: `;
            try {
                const errorData = await response.json();
                errorMessage += errorData.detail || errorData.message || 'Failed to load recommendations';
            } catch (e) {
                errorMessage += response.statusText || 'Failed to load recommendations';
            }
            throw new Error(errorMessage);
        }
        
        const data = await response.json();
        console.log('Recommendations response:', data);
        loadingEl.style.display = 'none';
        
        if (!data.recommendations || data.recommendations.length === 0) {
            emptyEl.style.display = 'block';
            if (data.count === 0) {
                emptyEl.innerHTML = '<p>No recommendations available yet. Start reading and interacting with works to get personalized recommendations!</p><p style="font-size: 0.9em; color: #6c757d;">Make sure you have:</p><ul style="font-size: 0.9em; color: #6c757d;"><li>Viewed some works</li><li>Rated some works</li><li>Or subscribed/bookmarked works</li></ul>';
            }
            return;
        }
        
        // Render recommendations
        listEl.innerHTML = data.recommendations.map(work => `
            <div class="recommendation-item" data-work-id="${work.id}">
                <h3><a href="${work.url || '#'}" target="_blank">${work.title || 'Untitled'}</a></h3>
                <p class="author">by ${work.author || 'Unknown'}</p>
                <p class="metadata">
                    ${work.fandoms || 'No fandom'} | 
                    ${work.rating || 'Not rated'} | 
                    ${work.word_count ? work.word_count.toLocaleString() + ' words' : 'Unknown length'} |
                    ${work.is_complete ? 'Complete' : 'Incomplete'}
                </p>
                <p class="summary">${work.summary ? stripHtml(work.summary) : 'No summary'}</p>
                <p class="score">Match: ${(work.score * 100).toFixed(1)}%</p>
                <div class="actions">
                    <button onclick="trackView(${work.id})">View</button>
                    <button onclick="trackSubscribe(${work.id}, true)">Subscribe</button>
                    <button onclick="trackBookmark(${work.id}, true)">Bookmark</button>
                    <button onclick="trackDropped(${work.id})" style="background-color: #dc3545; color: white;">Dropped</button>
                    <button onclick="hideRecommendation(${work.id})">Not interested</button>
                </div>
            </div>
        `).join('');
    } catch (error) {
        loadingEl.style.display = 'none';
        errorEl.textContent = error.message;
        errorEl.style.display = 'block';
    }
}

function stripHtml(html) {
    const tmp = document.createElement('DIV');
    tmp.innerHTML = html;
    return tmp.textContent || tmp.innerText || '';
}

async function trackView(workId) {
    try {
        await fetch('/api/v1/interactions/view', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user_id: 1, work_id: workId})
        });
        // Optionally open work detail page
        window.location.href = `/works/${workId}`;
    } catch (error) {
        console.error('Error tracking view:', error);
    }
}

async function trackSubscribe(workId, subscribed) {
    try {
        await fetch('/api/v1/interactions/subscribe', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user_id: 1, work_id: workId, subscribed})
        });
        // Refresh recommendations to reflect change
        loadRecommendations();
    } catch (error) {
        console.error('Error tracking subscription:', error);
    }
}

async function trackBookmark(workId, bookmarked) {
    try {
        await fetch('/api/v1/interactions/bookmark', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user_id: 1, work_id: workId, bookmarked})
        });
    } catch (error) {
        console.error('Error tracking bookmark:', error);
    }
}

async function trackDropped(workId) {
    try {
        const response = await fetch('/api/v1/interactions/dropped', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user_id: 1, work_id: workId})
        });
        
        if (response.ok) {
            // Remove from display since it's now marked as dropped
            loadRecommendations();
        } else {
            const error = await response.json();
            console.error('Error marking as dropped:', error);
            alert(`Error: ${error.detail || 'Failed to mark as dropped'}`);
        }
    } catch (error) {
        console.error('Error marking as dropped:', error);
        alert(`Error: ${error.message}`);
    }
}

async function hideRecommendation(workId) {
    // Find the recommendation item by work ID and remove it immediately
    const listEl = document.getElementById('recommendations-list');
    if (listEl) {
        // Find the item using data attribute
        const item = listEl.querySelector(`.recommendation-item[data-work-id="${workId}"]`);
        if (item) {
            // Remove with a fade-out animation
            item.style.transition = 'opacity 0.3s ease-out';
            item.style.opacity = '0';
            setTimeout(() => {
                item.remove();
                
                // Check if list is now empty
                const remainingItems = listEl.querySelectorAll('.recommendation-item');
                if (remainingItems.length === 0) {
                    const emptyEl = document.getElementById('empty-state');
                    if (emptyEl) {
                        emptyEl.style.display = 'block';
                        emptyEl.innerHTML = '<p>No more recommendations to show. Click "Apply Filters" to reload recommendations.</p>';
                    }
                }
            }, 300);
        }
    }
    
    // Optionally send feedback to backend (fire and forget)
    try {
        fetch('/api/v1/recommendations/feedback', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({user_id: 1, work_id: workId, liked: false})
        }).catch(error => {
            console.error('Error sending feedback (non-critical):', error);
        });
    } catch (error) {
        // Silently ignore errors - UI update is more important
        console.error('Error sending feedback (non-critical):', error);
    }
}

function toggleLoginFields() {
    const enableLogin = document.getElementById('enable-login').checked;
    const loginFields = document.getElementById('login-fields');
    loginFields.style.display = enableLogin ? 'block' : 'none';
}

async function discoverNewWorks() {
    const discoveringEl = document.getElementById('discovering');
    const statusEl = document.getElementById('discover-status');
    const errorEl = document.getElementById('error');
    const loadingEl = document.getElementById('loading');
    
    // Hide other elements
    loadingEl.style.display = 'none';
    errorEl.style.display = 'none';
    
    // Show discovering status
    discoveringEl.style.display = 'block';
    statusEl.textContent = 'Analyzing your preferences...';
    
    // Get login credentials if enabled
    const enableLogin = document.getElementById('enable-login').checked;
    const username = enableLogin ? document.getElementById('ao3-username').value : null;
    const password = enableLogin ? document.getElementById('ao3-password').value : null;
    
    // Validate credentials if login is enabled
    if (enableLogin && (!username || !password)) {
        discoveringEl.style.display = 'none';
        errorEl.textContent = 'Please enter both username and password when login is enabled.';
        errorEl.style.display = 'block';
        return;
    }
    
    try {
        // Call discovery endpoint
        const requestBody = {
            user_id: 1,
            max_works: 50,
            auto_scrape: true,
            login: enableLogin,
        };
        
        if (enableLogin) {
            requestBody.username = username;
            requestBody.password = password;
        }
        
        const response = await fetch('/api/v1/recommendations/discover', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(requestBody)
        });
        
        if (!response.ok) {
            let errorMessage = `HTTP ${response.status}: `;
            try {
                const errorData = await response.json();
                errorMessage += errorData.detail || errorData.message || 'Failed to discover works';
            } catch (e) {
                errorMessage += response.statusText || 'Failed to discover works';
            }
            throw new Error(errorMessage);
        }
        
        const data = await response.json();
        
        if (data.status === 'error') {
            statusEl.textContent = `Error: ${data.message}`;
            discoveringEl.style.display = 'none';
            errorEl.textContent = data.message;
            errorEl.style.display = 'block';
            return;
        }
        
        statusEl.textContent = `Found ${data.count} new works! Scraping metadata...`;
        
        // Clear password field for security
        if (enableLogin) {
            document.getElementById('ao3-password').value = '';
        }
        
        if (data.scraped_count > 0) {
            let message = `✓ Discovered and added ${data.scraped_count} new works to your database!`;
            if (data.total_found && data.total_found > data.scraped_count) {
                message += ` (Found ${data.total_found} total, ${data.count} were new)`;
            }
            if (data.failed_count > 0) {
                message += ` (${data.failed_count} works couldn't be scraped - may require login or have age verification)`;
            }
            if (data.search_url) {
                message += `\nSearch URL: ${data.search_url}`;
            }
            statusEl.textContent = message;
            
            // Wait 10 seconds, then reload recommendations
            setTimeout(() => {
                discoveringEl.style.display = 'none';
                loadRecommendations();
            }, 10000);
        } else if (data.count > 0) {
            let message = `Found ${data.count} new works, but `;
            if (data.total_found && data.total_found > data.count) {
                message = `Found ${data.total_found} works total (${data.count} new), but `;
            }
            if (data.failed_count > 0) {
                message += `${data.failed_count} couldn't be scraped (may require login) and `;
            }
            message += 'the rest may already be in your database.';
            if (data.search_url) {
                message += `\nSearch URL: ${data.search_url}`;
            }
            statusEl.textContent = message;
            setTimeout(() => {
                discoveringEl.style.display = 'none';
            }, 10000);
        } else {
            // No works found
            let message = 'No new works found.';
            if (data.total_found !== undefined && data.total_found > 0) {
                message = `Found ${data.total_found} works, but all were already in your database. Try different search criteria.`;
            } else if (data.search_url) {
                message = `No works found in search.\nSearch URL: ${data.search_url}`;
            } else {
                message = 'No new works found. Try interacting with more works first to build preferences!';
            }
            if (data.search_url) {
                message += `\nSearch URL: ${data.search_url}`;
            }
            statusEl.textContent = message;
            
            // Log search URL for debugging
            if (data.search_url) {
                console.log('Search URL used:', data.search_url);
            }
            
            setTimeout(() => {
                discoveringEl.style.display = 'none';
            }, 10000);
        }
    } catch (error) {
        discoveringEl.style.display = 'none';
        errorEl.textContent = `Error: ${error.message}`;
        errorEl.style.display = 'block';
    }
}

async function runAutoDiscovery() {
    const discoveringEl = document.getElementById('discovering');
    const statusEl = document.getElementById('discover-status');
    const errorEl = document.getElementById('error');
    const loadingEl = document.getElementById('loading');
    
    // Hide other elements
    loadingEl.style.display = 'none';
    errorEl.style.display = 'none';
    
    // Show discovering status
    discoveringEl.style.display = 'block';
    statusEl.textContent = 'Running automatic discovery with weighted searches...';
    
    try {
        const response = await fetch('/api/v1/recommendations/auto-discover?user_id=1&max_works=50', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
        });
        
        if (!response.ok) {
            let errorMessage = `HTTP ${response.status}: `;
            try {
                const errorData = await response.json();
                errorMessage += errorData.detail || errorData.message || 'Failed to run auto-discovery';
            } catch (e) {
                errorMessage += response.statusText || 'Failed to run auto-discovery';
            }
            throw new Error(errorMessage);
        }
        
        const data = await response.json();
        
        if (data.status === 'success') {
            statusEl.textContent = `✓ Auto-discovery completed! ${data.works_scraped} works added, ${data.works_discovered} discovered, ${data.searches_run} searches run`;
            
            // Wait 10 seconds, then reload recommendations
            setTimeout(() => {
                discoveringEl.style.display = 'none';
                loadRecommendations();
            }, 10000);
        } else {
            statusEl.textContent = data.message || 'Auto-discovery completed with no results';
            setTimeout(() => {
                discoveringEl.style.display = 'none';
            }, 10000);
        }
    } catch (error) {
        discoveringEl.style.display = 'none';
        errorEl.textContent = `Error: ${error.message}`;
        errorEl.style.display = 'block';
    }
}

// Load on page load
if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', loadRecommendations);
} else {
    // DOM is already loaded, call immediately
    loadRecommendations();
}

